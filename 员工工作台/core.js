/* The focused workspace uses only its authenticated local endpoints. */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const pmic = document.body.dataset.edition === 'pmic';
  const MIN_CONTEXT_BUDGET = 800;
  const MAX_CONTEXT_BUDGET = 32000;
  const DEFAULT_CONTEXT_BUDGET = pmic ? 16000 : 3200;
  if (pmic) document.title = 'AW · PMIC辅助工作台 V1.0 正式版';
  const systemDark = window.matchMedia('(prefers-color-scheme: dark)');
  const themes = { system: '跟随系统', light: '浅色', dark: '深色' };
  let theme = 'system';
  try {
    const saved = localStorage.getItem('aw.theme');
    if (Object.hasOwn(themes, saved)) theme = saved;
  } catch {}
  const dockPositions = [['left', '◧ 左侧'], ['bottom', '⬓ 下方'], ['right', '◫ 右侧']];
  const validDock = (key) => dockPositions.some(([k]) => k === key);
  let subDock = 'right';
  try {
    const saved = localStorage.getItem('aw.subdock');
    if (validDock(saved)) subDock = saved;
  } catch {}
  function applyTheme() {
    document.documentElement.dataset.theme = theme === 'system' ? (systemDark.matches ? 'dark' : 'light') : theme;
    window.dispatchEvent(new Event('aw-themechange'));
  }
  applyTheme();
  systemDark.addEventListener('change', () => {
    if (theme === 'system') applyTheme();
  });
  const h = (s) =>
    String(s ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
    );
  const graphemes = typeof Intl.Segmenter === 'function' && new Intl.Segmenter('zh-CN');
  // Display excerpts count graphemes. Prefilled fields also have a native UTF-16 maxlength.
  function short(s, n = 62, maxUnits = Infinity, suffix = '…') {
    const text = String(s ?? '');
    if (text.length <= Math.min(n, maxUnits)) return text;
    let end = 0, count = 0;
    for (const part of graphemes ? graphemes.segment(text) : text) {
      const size = (part.segment ?? part).length;
      if (count++ === n || end + size > maxUnits) break;
      end += size;
    }
    return end < text.length ? text.slice(0, end) + suffix : text;
  }
  const smallDate = (s) => {
    const d = new Date(s);
    return Number.isNaN(+d)
      ? '—'
      : d.toLocaleString('zh-CN', {
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
          hour12: false,
        });
  };
  const kinds = {
    note: '随手记',
    rule: pmic ? '设计规范 / 硬边界' : '工作规范',
    target: pmic ? '项目规格指标' : '设计指标',
    decision: '设计决定',
    evidence: '原始依据',
    lesson: '设计经验',
    counterexample: '反例',
    question: '待解问题',
  };
  const isRefInventoryCard = (c) => Array.isArray(c?.tags) && c.tags.includes('参考设计清单');
  const sandboxFullyVerified = (s) => Array.isArray(s?.checks) && s.checks.length >= 1 &&
    s.checks.every((c) => c.status === 'passed') &&
    (!pmic || s.checks.some((c) => c.name?.trim() && !c.name.trim().startsWith('[算式复算]')));
  let cockpitTierFilter = '';
  const labels = {
    queued: '排队',
    waiting: '等前置',
    running: '执行中',
    asking: '待你拍板',
    blocked: '受阻',
    review: '待判断',
    done: '已交付',
    approved: '已接收',
    failed: '未完成',
    stopped: '已停止',
    proposed: '待审阅',
    returned: '已退回',
    active: '现行',
    retired: '已撤回',
    draft: '待核',
    stale: '需复查',
  };
  const flows = { design: '技术与研发', technical: '技术预研', distill: '整理意见' };
  const maturityStages = {
    m1: ['M1 初版破局', '主拓扑与场景边界框定 · 参照 PDK 特征正向推导，次级假设挂账不打断', '高宽容'],
    m2: ['M2 内部与 PVT', '细化子支路衔接、偏置失配与极限 PVT 角落裕量', '中宽容'],
    m3: ['M3 接口联调', '核销上下游真实扇出阻抗、阈值与启动/保护时序握手', '严接口'],
    m4: ['M4 后仿签核', '版图 PEX 寄生回代、热电 SOA 与全部挂账清零签核', '零宽容'],
  };
  function maturityOf(r) {
    if (r.flow === 'distill') return '';
    const stage = r.maturityStage || r.decisionDesk?.stage || 'm1';
    return Object.hasOwn(maturityStages, stage) ? stage : 'm1';
  }
  const roleIds = ['architect', 'design', 'layout', 'rd_budget', 'rd_interface', 'rd_floorplan', 'rd_interconnect'];
  const PMIC_MULTI_RAIL_RE = /多轨|多通道|多路(?:输出|电源|Buck|LDO|DC-DC)|电源树|上下电序列|时序仲裁|(?<![A-Za-z0-9_])(?:PMBus|I2C|SPI|DVS|AVS|VID)(?![A-Za-z0-9_])|(?:[2-9]|\d{2,})\s*路\s*(?:Buck|LDO|Boost|DC-DC|电源|输出|通道)/i;
  // Consume a negated phrase in full so its inner 反哺校准 cannot trigger a second match.
  const PMIC_NEGATION = /(?:不|没|未|勿|免|非|无需|毋须|切勿|不得)(?:需要|要|用|必|再|做|搞|进行|开展|执行|包含|含|涉及|考虑|看|查){0,2}\s*/.source;
  const PMIC_RECONCILIATION_RE = new RegExp(`(${PMIC_NEGATION})?(?:模块实算反哺(?:校准)?|反哺校准|回填调平|原配额.*?实算|实算.*?原配额)`, 'g');
  const PMIC_LAYOUT_RE = new RegExp(`(${PMIC_NEGATION})?(?:版图|布线|布局|走线|护环|过孔|(?<![A-Za-z0-9_])(?:layout|DRC|LVS|PEX)(?![A-Za-z0-9_]))`, 'gi');
  const hasLayoutIntent = (s) => [...String(s || '').matchAll(PMIC_LAYOUT_RE)].some((m) => !m[1]);
  // Earlier queues also mark the feasibility/research lead as "work". It precedes both waves.
  const isRdWork = (s) => s?.phase === 'work' && !['research', 'feasibility'].includes(s.worker);
  const secondWave = (s) => Number(s.wave || s.coreWave || 1) === 2;
  function workWaves(steps) {
    const first = [], second = [];
    for (const s of steps) {
      if (isRdWork(s)) (secondWave(s) ? second : first).push(s);
    }
    return first.length && second.length ? [first, second] : null;
  }
  function waveBadge(s, waves) {
    if (!waves || !isRdWork(s)) return '';
    const wave = secondWave(s) ? 2 : 1;
    return `<span class="pmic-wave-badge" data-wave="${wave}">第${wave}梯队</span>`;
  }
  const latestResult = (step) => step?.history?.findLast((x) => x.kind === 'result');
  const resultVersion = (step) => latestResult(step)?.version || 0;
  function isDrillableBranch(r, s) {
    if (!pmic || r?.flow !== 'design' || r.taskTier !== 'module' || !isRdWork(s) ||
        !['done', 'review'].includes(s.state)) return false;
    if (!latestResult(s)?.text?.trim()) return false;
    const steps = r.steps || [];
    const upstream = Array.isArray(s.deps) && s.deps.length
      ? s.deps.map((id) => steps.find((step) => step.id === id))
      : [steps[0], ...(secondWave(s) ? steps.filter((step) => isRdWork(step) && !secondWave(step)) : [])];
    return upstream.every((step) => ['done', 'review', 'approved'].includes(step?.state) &&
      (!s.coreInputs || resultVersion(step) === s.coreInputs[step.id]));
  }
  const reconciliationRows = [
    ['architect', '顶层闭环与 Verilog-A 行为参数回代校准', '按已完成模块实算指标回代校准顶层闭环极零点、传播延迟与 Verilog-A 行为级模型参数，保留未变动模块架构。'],
    ['rd_budget', '四本系统总账实算差值对账与重调平', '逐项对比原架构配额与已完成模块实算 Iq、失调误差、带宽延迟及损耗差值，重调平全芯片四本总账。'],
    ['rd_interface', '跨模块真实阻抗、扇出电容与时序握手核销', '依据第一梯队校准的行为模型和重调平的四本总账，按实算阻抗、扇出电容与阈值迟滞刷新关联模块的 aw-topology targets/interface 与挂账清单。', 2],
  ];
  const multiRailRow = ['rd_interface', '多轨序列仲裁与数字接口架构', '依据第一梯队各轨电源裕量、启动电流和 SOA，设计上下电依赖、故障仲裁与数字接口。量化时序容差、并发浪涌和异常默认值，给出【跨域参数/配额调优建议】。', 2];
  const analogLayoutCheck = ['rd_floorplan', '功率调整与敏感差分对布局对称及寄生耦合核查', '依据首轮支路摆幅、功耗和高阻节点，核对热梯度、差分对称与寄生耦合，量化精度和相位裕度代价。', 2];
  const tierLabels = {
    system: 'L1 系统拆解 · 物理域协同 → 四本总账与模块任务书',
    module: 'L2 模块级 · 支路设计与专员核查',
    subblock_opt: 'L3 小模块优化 · 多方案并行竞标 → 优中选优',
  };
  const tierPresets = [
    ['arch_route_eval', '🧭 L1 架构选型：3 路线定量比选 → 拍板主路线', 'subblock_opt', 'feasibility', [
      ['architect', '路线A：瞬态响应与带宽优先架构', '按规格与 PDK 耐压/功率器件能力评估快速环路调制路线，量化交越带宽、瞬态上限与功耗/稳定性代价。'],
      ['architect', '路线B：超低静态功耗与轻载效率优先架构', '评估低功耗睡眠/自适应调制路线，量化静态电流 Iq 总账、轻载效率收益与模式切换纹波风险。'],
      ['architect', '路线C：高鲁棒精简外围与面积折中架构', '评估外围 BOM 最简、补偿与保护最稳健的折中架构，量化芯片面积、损耗大账与量产容差裕量。'],
    ]],
    ['system_4mod', '🏛 L1 系统拆解 · 两梯队四大物理域 + 总工签核', 'system', 'feasibility', [
      ['architect', '功率与驱动级架构', '对比功率拓扑，按工况与 PDK 核定功率管 Ron·A / Qg / Cgg 选型包络、电流采样增益 Ri、栅极驱动与死区传播延迟 tdrv、开关损耗与热电 SOA。给出各工作点被控功率级 Gvd(s)、开关节点约束与参数来源，附 aw-calc。'],
      ['rd_budget', '基准偏置与片内供电架构', '核定 BGR 基准 VREF 容差与温漂、VDD_INT 带载上限与瞬态裕量、偏置树。为四本全局总账建立弹性配额池，列明 Iq、3σ 精度 RSS 的相关性假设、带宽与延迟、功率损耗与热阻的工况和余量，附 aw-calc。'],
      ['architect', '控制级与环路调制架构', '用第一梯队交付的 Gvd(s)/Cgg/Ri/tdrv/VDD_INT/VREF 设计调制与补偿环路、轻重载切换，核算全工况相位裕度与瞬态恢复。交付 Spectre Verilog-A 闭环行为模型，按需提出【跨域参数/配额调优建议】。', 2],
      ['rd_interface', '保护监测与时序状态机架构', '按第一梯队 SOA 窗口、tdrv 与 VREF 容差设计 UVLO/OVP/OCP/OTP 迟滞及软启动状态机，核对前沿消隐（LEB）+ 关断总延迟 < SOA 极限脉宽。汇总 P1～P3《个体模块设计任务书》（phase/targets/interface），按需提出【跨域参数/配额调优建议】。', 2],
    ]],
    ['module_3sub', '🧩 L2 模块级 · 两梯队支路设计 + 专员核查', 'module', 'feasibility', [
      ['design', '输入采样与核心放大/比较通路', '按输入共模和源阻抗设计采样与放大或比较级，核算增益、失调、噪声与传输延迟。'],
      ['design', '输出驱动缓冲与摆幅钳位级', '按扇出与负载边界设计缓冲和钳位级，核算输出摆幅、带载摆率与过载恢复。'],
      ['design', '偏置电流镜与零极点补偿支路', '按前级增益和输出负载统筹偏置与补偿，核算极零点、带宽和最坏相位裕度，比较改动结构与重分配电流的收益。', 2],
      analogLayoutCheck,
    ]],
    ['opt_3circuit', '🏆 L3 小模块电路：3 方案竞标 → 优中选优', 'subblock_opt', 'feasibility', [
      ['design', '方案A：拓扑支路微调与动态增强', '评估增加辅助动态加速/校零支路方案，量化性能提升幅度与额外功耗/稳定性代价。'],
      ['design', '方案B：Gm/Id 尺寸与工作点重分配', '不改主拓扑，重分配关键管宽长比与偏置电流，量化最坏 PVT 下的裕量改善与面积代价。'],
      ['design', '方案C：寄生/失配鲁棒与最小改动折中', '聚焦抑制关键节点寄生与器件失配敏感度，给出风险最低的最小参数微调方案。'],
    ]],
    ['opt_3layout', '🧱 L3 小模块版图：3 方案竞标 → 优中选优', 'subblock_opt', 'research', [
      ['layout', '方案A：主功率低感宽铜与多排孔阵列', '优先极致压缩大电流/SW 回路寄生电阻电感与压降，量化面积与金属层占用代价。'],
      ['layout', '方案B：共心对称匹配与双层护环隔离', '优先敏感差分/镜像管共心匹配、屏蔽走线与衬底噪声/闩锁隔离，量化寄生电容变化。'],
      ['layout', '方案C：紧凑面积与热电迁移均衡折中', '在现有面积框内均衡热源间距、电迁移电流密度余量与改版绕线工作量。'],
    ]],
  ];
  const tierPresetAcceptance = {
    arch_route_eval: '在同一输入输出与负载瞬态工况下输出候选架构定量对比矩阵、四本系统大账初算、首选与备选路线及淘汰依据。',
    system_4mod: '交付六章系统架构、四本全局总账配额表、可运行 Spectre Verilog-A 行为级闭环模型及带 phase/targets/interface 的片内模块任务书拓扑。',
    module_3sub: '对照任务书和 PDK DC/AC 特征，模拟/功率支路按 gm/Id 或 μCox 推导工作点与初值，数字逻辑支路核对状态转移与同步复位时序，版图支路核对匹配与回路寄生压降。核对配额与上下游接口，注明工况、依据和待验证项，提炼模块设计经验。',
  };
  const names = pmic
    ? { home: '主控台', specs: '目标与规格', arch: '项目架构', review: '图纸与验证', flow: 'AI 作业', memory: '知识库', team: '团队协同' }
    : { home: '主控台', review: '图纸', memory: '知识', flow: '技术与研发', team: '团队', runs: '记录', archive: '知识存档' };
  const icons = {
    home: 'M3 3h7v7H3zM14 3h7v4h-7zM14 11h7v10h-7zM3 14h7v7H3z',
    specs: 'M4 3h16v18H4zM8 7h8M8 11h8M8 15h5',
    arch: 'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
    memory: 'M3 4q5-2 9 1v16q-4-3-9-1zM12 5q4-3 9-1v16q-4-2-9 1M6 9h3M6 13h3',
    flow: 'M3 8h6v8H3zM15 3h6v6h-6zM15 15h6v6h-6zM9 12h3V6h3M12 12v6h3',
    review: 'M4 3h16v18H4zM8 8h8M8 14l3 3 5-6',
    team: 'M9 3h6v6H9zM3 15h6v6H3zM15 15h6v6h-6zM12 9v3M6 15v-3h12v3',
    runs: 'M3 12a9 9 0 1 0 2-6L2 9M2 3v6h6M12 6v6l4 2',
    archive: 'M3 4h18v4H3zM5 8v12h14V8M10 12h4',
  };
  const icon = (k) =>
    `<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[k]}"/></svg>`;
  const projectWriteActions = new Set([
    'designArchModule', 'designArchSection', 'refreshArchFromSpecs', 'sandboxToProposal', 'distillJobCards', 'flowCompose',
    'newArchFlow', 'editArch', 'publishRunArch', 'distillArchCards', 'distillArchSection', 'distillArchBlock', 'releasePausedRun',
    'newCard', 'newSpecCard', 'promoteCard', 'importDocCards', 'importPlanDocCards', 'previous', 'collect',
    'newSandbox', 'forkSandbox', 'editSandbox', 'delSandbox', 'jobSandbox', 'newReview', 'jobReview',
    'cleanupOrphans', 'answerChoice', 'operate', 'newFlow', 'distill', 'useCard', 'resume',
    'teamCoSync', 'teamPublish', 'teamCard', 'teamCommand', 'teamNew', 'teamAI', 'teamAdoptSketch',
    'teamProposalNew', 'teamProposalSupplement', 'teamProposalDecide', 'teamSeat', 'teamLeave', 'teamRetarget', 'teamTakeoverReq', 'teamTakeoverDecide',
    ...(pmic ? ['directDispatch', 'relayDesignModule', 'relayNextStep', 'relayArchRisk', 'relayFirstSandbox',
      'dismissRun', 'refreshRetryStep', 'openCompactChecklists', 'advanceMaturityRun', 'releaseRunDecision', 'returnRunFixes',
      'newArchEvalFlow', 'adoptWinnerToSystemArch', 'reconcileArchFromModules', 'reevaluateAllArchs', 'drillSubblockOpt',
      'adoptVerdictSandbox', 'continueWinnerRun', 'captureVerdictCounterexamples', 'promoteSandboxBaseline', 'switchSandboxToProposal',
      'openModuleSignalFlow', 'extractModuleArchFromRun', 'openPatchSystemArch',
      'openSignalFlowModal', 'drawingToSignalFlow', 'collabPublishArch', 'adoptSharedArch'] : []),
  ]);
  const btn = (action, label, key = '', css = '', extra = '') =>
    projectWriteActions.has(action) && projectReadOnly() ? '' :
      `<button type="button" data-do="${action}" data-key="${h(key)}" class="${css}" ${extra}>${h(label)}</button>`;
  const expandedText = new Set();
  let clampFrame;
  function scheduleClamps() {
    if (!clampFrame) clampFrame = requestAnimationFrame(syncClamps);
  }
  // Measure after layout so narrow columns and explicit line breaks get the same controls.
  function syncClamps() {
    clampFrame = 0;
    const rows = [...document.querySelectorAll('#content .aw-clamp, #panel[open] .aw-clamp')].map((block) => ({
      block, clipped: block.scrollHeight > block.clientHeight + 1,
    }));
    for (const { block, clipped } of rows) {
      const key = block.dataset.clampKey, open = expandedText.has(key);
      const anchor = block.closest('h3') || block;
      const next = anchor.nextElementSibling;
      if (next?.matches('.aw-more')) {
        if (!clipped && !open) next.remove();
      } else if (clipped || open) {
        block.id ||= 'text-' + uid();
        anchor.insertAdjacentHTML('afterend', btn('toggleClamp', open ? '收起' : '展开全文', '', 'plain mini aw-more',
          `data-clamp-key="${h(key)}" aria-controls="${h(block.id)}" aria-expanded="${open}"`));
        // A new control narrows the adjacent title and summary in this grid.
        if (anchor.parentElement.matches('.inbox-subject')) scheduleClamps();
      }
    }
  }
  window.addEventListener('resize', scheduleClamps);
  document.addEventListener('toggle', scheduleClamps, true);
  function clampProps(key, lines) {
    scheduleClamps();
    const cls = 'aw-clamp' + (expandedText.has(key) ? ' is-expanded' : '');
    const attrs = `data-clamp-key="${h(key)}" style="--clamp:${lines}"`;
    return { cls, attrs };
  }
  function clamp(text, key, lines = 5, tag = 'div', css = 'wrap', label = '') {
    const { cls, attrs } = clampProps(key, lines);
    return `<${tag} class="${cls} ${css}" ${attrs}>${label ? '<b>' + h(label) + '</b>　' : ''}${h(text)}</${tag}>`;
  }
  function titleLink(action, title, id, area, heading = true) {
    const { cls, attrs } = clampProps(area + ':' + action + ':' + id, 2);
    const link = btn(action, title, id, 'textlink ' + cls, attrs);
    return heading ? '<h3>' + link + '</h3>' : link;
  }
  function toggleClamp(button) {
    const key = button.dataset.clampKey, open = !expandedText.has(key);
    const block = $(button.getAttribute('aria-controls'));
    if (open) expandedText.add(key);
    else expandedText.delete(key);
    block.classList.toggle('is-expanded', open);
    button.setAttribute('aria-expanded', String(open));
    button.textContent = open ? '收起' : '展开全文';
    scheduleClamps();
    if (!open) button.scrollIntoView({ block: 'nearest' });
  }
  const option = (value, label, selected) =>
    `<option value="${h(value)}" ${value === selected ? 'selected' : ''}>${h(label)}</option>`;
  const tag = (s, cls = '') => `<span class="chip ${cls}">${h(s)}</span>`;
  const status = (s) =>
    tag(
      labels[s] || s,
      ['done', 'approved', 'active'].includes(s)
        ? 'ok'
        : ['blocked', 'failed'].includes(s)
          ? 'issue'
          : ['asking', 'review', 'proposed', 'stale', 'returned', 'draft'].includes(s)
            ? 'warn'
            : 'info',
    );
  const uid = () => crypto.randomUUID();
  const empty = (title, detail = '') => `<div class="empty"><strong>${h(title)}</strong>${h(detail)}</div>`;
  const field = (label, name, value = '', max = 160, placeholder = '', rows = 0, required = false) =>
    `<label class="form-group"><span>${h(label)}</span>${rows ? `<textarea name="${name}" rows="${rows}" maxlength="${max}" placeholder="${h(placeholder)}" ${required ? 'required' : ''}>${h(value)}</textarea>` : `<input name="${name}" maxlength="${max}" value="${h(value)}" placeholder="${h(placeholder)}" ${required ? 'required' : ''}>`}</label>`;
  function countField(input, title = true, action = '预览') {
    const hint = document.createElement('small');
    hint.className = 'aw-count';
    hint.id = 'count-' + uid();
    // The hint describes the input without changing its accessible name on every edit.
    hint.setAttribute('aria-hidden', 'true');
    input.setAttribute('aria-describedby', hint.id);
    input.after(hint);
    function update() {
      const n = input.value.length, max = input.maxLength, excess = n - max;
      hint.textContent = (title ? '建议精炼在 48 字内 · ' : '') + `当前 ${n} / 上限 ${max}` +
        (!title && excess > 0 ? `（超出 ${excess} 字，请精简后再${action}）` : '');
      hint.classList.toggle('is-over', excess > 0);
      if (!title) input.setAttribute('aria-invalid', String(excess > 0));
      return excess > 0;
    }
    input.addEventListener('input', update);
    update();
    return update;
  }
  const reasonPresets = {
    retireSpec: [
      '板级/外围应用内容，芯片设计暂不考虑',
      '非本目标子型号规格，本项目不适用',
      '封装或量产外部测试项，电路设计阶段暂不纳入',
      '与既有规格基线重复，合并保留主条目',
      '需求边界待上游重定义，暂撤回',
    ],
    retireKnowledge: [
      '板级或外部环境问题，非芯片内部设计约束',
      '仅适用旧工艺或旧拓扑，当前项目不复用',
      '已被新版仿真或实测结论推翻更新',
      '与既有现行经验卡重复，已合并归档',
    ],
    rule: [
      '项目硬边界要求，器件耐压与可靠性红线不可越过',
      '明确保护触发与恢复机制，锁定设计约束',
      '减少功率回路与敏感节点寄生耦合',
      '保障全负载与工作模式切换环路稳定',
      '模拟/PMIC通用架构规范，核对原件采纳',
    ],
    question: [
      '已完成立项架构拍板，锁定选型边界',
      '确认保护动作与模式切换设计策略',
      '补充确认测试工况，更新待核基线',
    ],
    target: [
      '项目核心指标要求，核对原件数值与单位无误',
      '明确测试工况与极值，作为仿真验收判据',
      '按目标子型号锁定电气规格参数',
      '兼顾 PVT 工艺角全温全压余量收敛指标',
      '经前仿评估校准后微调目标限值',
    ],
    knowledge: [
      '模拟/PMIC通用设计做法，核实有效',
      '减少寄生电阻电感与高频耦合干扰',
      '保障环路裕度与模式切换瞬态稳定',
      '抑制 SW 振铃过冲与衬底电流注入',
      '兼顾 PVT 工艺角余量与功耗面积折中',
      '经前仿/后仿或实测验证，纳入设计规范',
    ],
    goal: [
      '收敛顶层核心输入输出、功耗与负载指标',
      '去除外围包装描述，仅保留芯片核心设计基线',
      '同步立项变更，更新工作模式与保护功能配置',
      '随阶段评审校准顶层性能指标范围',
    ],
  };
  function bindReasonPresets(form, fieldName, getPresets) {
    const textarea = form.elements[fieldName], group = document.createElement('div');
    group.className = 'reason-presets';
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', '常用理由快捷填入');
    // Keep the buttons outside the textarea's implicit label.
    (textarea.closest('.form-group') || textarea).after(group);
    const values = () => JSON.stringify([...new FormData(form)]);
    const initial = values(), initiallyUnsaved = form.dataset.unsaved;
    const splitReasons = () => textarea.value.split(/\s*[；;]+\s*/).map((part) => part.trim()).filter(Boolean);
    function sync() {
      const parts = splitReasons(), prefixLength = parts.join('；').length + (parts.length ? 1 : 0);
      for (const chip of group.children) {
        const phrase = chip.dataset.reasonChip, picked = parts.includes(phrase);
        chip.classList.toggle('is-picked', picked);
        chip.setAttribute('aria-pressed', String(picked));
        chip.disabled = !picked && textarea.maxLength >= 0 && prefixLength + phrase.length > textarea.maxLength;
      }
    }
    function render() {
      group.innerHTML = getPresets().map((phrase) =>
        `<button type="button" class="reason-chip" data-reason-chip="${h(phrase)}">${h(phrase)}</button>`
      ).join('');
      sync();
    }
    group.addEventListener('click', (event) => {
      const chip = event.target.closest('[data-reason-chip]');
      if (!chip || chip.disabled) return;
      const phrase = chip.dataset.reasonChip, parts = splitReasons();
      textarea.value = (parts.includes(phrase) ? parts.filter((part) => part !== phrase) : [...parts, phrase]).join('；');
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
      if (!initiallyUnsaved && values() === initial) {
        delete form.dataset.unsaved;
        const sub = textarea.closest('#subPanel');
        if (sub) delete sub.dataset.unsaved;
      }
    });
    textarea.addEventListener('input', sync);
    render();
    return render;
  }
  const check = (name, label, checked = false) =>
    `<label class="check"><input type="checkbox" name="${h(name)}" ${checked ? 'checked' : ''}><span>${h(label)}</span></label>`;
  const note = (s, warn = false) => `<div class="hint ${warn ? 'attn' : ''}">${h(s)}</div>`;
  const listText = (val) =>
    String(val || '')
      .split(/[,，\n；;、]+/u)
      .map((v) => v.trim())
      .filter(Boolean);
  const role = (id) => state.roles.find((r) => r.id === id) || { name: '—', role: id, center: '' };
  const card = (id) => state.cards.find((c) => c.id === id);
  const run = (id) => state.runs.find((r) => r.id === id);
  let state = { project: null, projects: [], roles: [], cards: [], runs: [] },
    token = '',
    page = 'home',
    flowView = 'compose',
    selectedRunId = '',
    taskDraft = null,
    planDraft = {},
    filter = 'all',
    libraryFilter = pmic ? 'project' : 'all',
    search = '',
    kind = '',
    limit = 32;
  let specSearch = '', specKind = '', specFilter = 'all', specLimit = 32, specSearchTimer;
  const specExpandExceptions = new Set();
  let expandAllSpecs = false;
  const isSpecCardOpen = (id) => expandAllSpecs ? !specExpandExceptions.has(id) : specExpandExceptions.has(id);
  const memExpansion = pmic ? {
    project: { all: false, exceptions: new Set() },
    personal: { all: false, exceptions: new Set() },
  } : null;
  const memDeck = (library = libraryFilter) => memExpansion[library === 'personal' ? 'personal' : 'project'];
  const isMemCardOpen = (id) => memDeck().all !== memDeck().exceptions.has(id);
  const memToggleLabel = () => memDeck().all ? '叠放收起' : '展开全部';
  const batchAudits = pmic ? new Map() : null;
  const filteredBatchIds = pmic ? new Map() : null;
  const pendingBatchSearch = pmic ? new Set() : null;
  const verdictCaptures = pmic ? new Map() : null;
  const batchReason = '批量查重核实通过，采纳为现行';
  let cardSearchReq = 0, specSearchReq = 0;
  let reviewData = { items: [], sandboxes: [], scratch: {} },
    viewing = null,
    viewedMaterial = null,
    pollHandle,
    toastHandle,
    seq = 0,
    modalSerial = 0,
    reviewSerial = 0,
    drawerEpoch = 0,
    openIntent = 0,
    projectEpoch = 0,
    renderedEpoch = 0,
    focusRunId = '',
    inboxExpanded = false,
    drawer = null,
    pendingRender = false,
    pointerDownActive = false,
    renderFailed = false,
    sessionExpired = false,
    sessionEpoch = 0,
    locked = false,
    offline = false;
  const loginHint = '登录已过期，草稿已保留。请保持此页打开，从桌面启动器重新登录，完成后本页会自动恢复。';
  const projectHint = '项目或页面已变化，请刷新后核对当前项目再提交。';
  const pendingCaptures = new Map();
  const pendingRestores = new Map();
  const choiceDrafts = new Map();
  const project = () => state.project?.id || '';
  const activePdkProfiles = () => (state.pdkRegistry?.pdkProfiles || []).filter((p) => !p.archived);
  const readOnlyHint = '本机仅保留只读项目副本，可查阅资料或吸收到本人知识。';
  function projectReadOnly() {
    const room = state.collab;
    // Older snapshots expose the roster instead of me. Offline members can still queue changes.
    return !!room?.enabled && (room.readOnly || ('me' in room ? !room.me :
      !room.members?.some((m) => m.memberId === room.memberId)));
  }
  // A project can be left and reopened while a request is in flight.
  function guardUI(opening = false) {
    if (opening) openIntent++;
    const epoch = projectEpoch, panel = modalSerial, review = reviewSerial, activeDrawer = drawerEpoch, intent = openIntent;
    return () => !stopped && epoch === projectEpoch && panel === modalSerial && review === reviewSerial &&
      activeDrawer === drawerEpoch && intent === openIntent;
  }
  function bindProject(form) {
    form.dataset.projectId = project();
    form.dataset.projectEpoch = String(projectEpoch);
  }
  function boundToProject(form) {
    return form?.isConnected && form.dataset.projectId === project() &&
      form.dataset.projectEpoch === String(projectEpoch) && !renderFailed && renderedEpoch === projectEpoch;
  }
  function setMenu(open) {
    document.body.classList.toggle('sideOpen', open);
    $('menuButton').setAttribute('aria-expanded', String(open));
    $('workspaceBody').inert = open || !!drawer;
    if (open) $('workspaceMenu').querySelector('[data-do=closeMenu]').focus();
    else if ($('workspaceMenu').contains(document.activeElement) && $('menuButton').getClientRects().length)
      $('menuButton').focus({ preventScroll: true });
  }
  const heading = (title, detail, actions = '') =>
    `<div class="row page-heading"><div><h1>${h(title)}</h1><p>${h(detail)}</p></div><div class="buttonbar">${actions}</div></div>`;
  const firstKey = () => {
    try {
      return localStorage.getItem('core.last-project') || '';
    } catch {
      return '';
    }
  };
  function remember(pid) {
    try {
      localStorage.setItem('core.last-project', pid);
    } catch {}
  }
  function toast(s, error = false) {
    clearTimeout(toastHandle);
    const box = $('toast');
    box.hidden = false;
    box.dataset.error = String(error);
    box.textContent = short(s, 72);
    if (error && (box.textContent !== s || box.scrollHeight > box.clientHeight + 1)) {
      $('alert').textContent = s;
      $('alert').hidden = false;
    }
    toastHandle = setTimeout(() => (box.hidden = true), 4600);
  }
  function tell(s) {
    if ($('panel').open && $('panelError')) {
      $('panelError').textContent = s;
    } else toast(s, true);
  }
  function online(ok, msg = '') {
    offline = !ok;
    document.body.classList.toggle('offline', !ok);
    const sync = $('sync'), text = ok ? '本机 · ' + new Date().toLocaleTimeString('zh-CN', { hour12: false }) : '未连接';
    if (!pmic || sync.textContent !== text) sync.textContent = text;
    $('alert').hidden = ok && !msg;
    $('alert').textContent = msg;
  }
  function anySignal(signals) {
    const list = Array.from(signals);
    if (typeof AbortSignal.any === 'function') return AbortSignal.any(list);
    const controller = new AbortController();
    const aborted = list.find((signal) => signal.aborted);
    function abort(event) {
      for (const signal of list) signal.removeEventListener('abort', abort);
      controller.abort(event.target.reason);
    }
    if (aborted) controller.abort(aborted.reason);
    else for (const signal of list) signal.addEventListener('abort', abort, { once: true });
    return controller.signal;
  }
  const sessionWaiters = new Set();
  function waitSessionReady(signal) {
    signal.throwIfAborted();
    if (stopped) throw Error('会话已结束');
    if (!sessionExpired && token) return;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => finish(Error(loginHint)), 300000);
      const abort = () => finish(signal.reason);
      function finish(error) {
        clearTimeout(timer);
        signal.removeEventListener('abort', abort);
        sessionWaiters.delete(finish);
        if (error) reject(error);
        else resolve();
      }
      sessionWaiters.add(finish);
      signal.addEventListener('abort', abort, { once: true });
    });
  }
  async function requestCore(query, data, raw, signal, { detachSession = false, retried = false } = {}) {
    // A foreground parser can move to the background while its response is in flight.
    const detached = () => typeof detachSession === 'function' ? detachSession() : detachSession;
    if (detached() && (sessionExpired || !token)) await waitSessionReady(signal);
    if (sessionExpired) throw Error(loginHint);
    const session = sessionEpoch, epoch = projectEpoch, sentToken = token;
    const url = '/api/core?' + new URLSearchParams(query);
    const headers = data ? { 'Content-Type': 'application/json', 'X-AW-Token': token } : {};
    // Session renewal has its own deadline. Each fetch gets a fresh network timeout.
    const timeout = ['planTask', 'analyzeKnowledge', 'ingestDocument', 'simplifyGoal', 'distillArchitectureCards',
      'stage', 'wave', 'stageSandbox', 'saveSandbox',
      'convertKnowledgeCard', 'updateLocalSource', 'previewProjectArchive', 'archiveAndDeleteProject'].includes(data?.action) ||
      (pmic && ['batchAnalyzeKnowledge', 'askAssistant', 'scanCadenceProject', 'testCadenceEnv',
        'dismissRun', 'refreshAndRetryStep', 'compactModuleChecklists',
        'quickCutInProject', 'bindProjectCadence',
        'saveRegistryEntry', 'previewProjectProfile', 'applyProjectProfile', 'checkCadenceUpdates',
        'inspectExternalLibrary', 'synthesizeExternalLibrary', 'importExternalLibrary'].includes(data?.action)) ||
      data?.spec?.systemRoots?.length ? 120000 : 30000;
    const response = await fetch(url, {
      method: data ? 'POST' : 'GET',
      headers,
      body: data ? JSON.stringify(data) : undefined,
      cache: 'no-store',
      signal: detachSession ? anySignal([signal, AbortSignal.timeout(timeout)]) : signal || AbortSignal.timeout(timeout),
    });
    if (response.status === 401 && session === sessionEpoch && hasDraft()) expireSession();
    if (!detached() && session !== sessionEpoch) throw Error(sessionExpired ? loginHint : '登录已更新，请重新核对后确认。');
    if (!response.ok) {
      const d = await response.json().catch(() => ({}));
      if (detached() && !retried && (response.status === 401 || response.status === 403 || d.error === loginHint)) {
        if (session === sessionEpoch && !stopped) {
          if (d.error === loginHint) expireSession();
          else if (response.status === 403 && sentToken === token) void renewToken();
        }
        await waitSessionReady(signal);
        // Only detached jobs can replay. Keep the same project, payload and requestId.
        return requestCore(query, data, raw, signal, { detachSession: true, retried: true });
      }
      if (!detached() && response.status === 403 && data && session === sessionEpoch && epoch === projectEpoch && !stopped) {
        if (headers['X-AW-Token'] === token || handshake) await renewToken();
        throw Error(sessionExpired ? loginHint : token
          ? '会话已更新，本次未提交。请核对内容并再次确认。'
          : '会话已变化，本次未提交。请刷新状态后再次确认。');
      }
      throw Object.assign(Error(d.error || '没有收到有效回执，请检查本机服务。'), {
        status: response.status, retryAfter: response.headers.get('Retry-After'),
      });
    }
    if (raw) return response;
    const result = response.status === 204 ? null : await response.json();
    if (!detached() && session !== sessionEpoch) throw Error(sessionExpired ? loginHint : '登录已更新，请重新核对后确认。');
    return result;
  }
  let reviewSeq = 0, latestReviews;
  // The collaboration module also requests listings through this entry point.
  function api(query = {}, data, raw = false, signal = null, opts) {
    if (query.read !== 'reviews') return requestCore(query, data, raw, signal, opts);
    return readReviews(query);
  }
  async function readReviews(query) {
    const epoch = projectEpoch, session = sessionEpoch;
    let request = latestReviews = { key: ++reviewSeq, pid: query.project, flight: requestCore(query) };
    // A foreground recheck can overtake a poll (or vice versa). Both must observe the newer listing.
    for (;;) {
      const rd = await request.flight;
      if (epoch !== projectEpoch || session !== sessionEpoch || stopped || latestReviews.pid !== query.project)
        throw Error(sessionExpired ? loginHint : projectHint);
      if (request.key === reviewSeq) {
        if (!Array.isArray(rd?.items)) throw Error('审阅清单不完整，请刷新后核对。');
        return rd;
      }
      request = latestReviews;
    }
  }
  let stateRequest = 0, handshake = null;
  async function readState(pid, after) {
    const key = ++stateRequest, epoch = projectEpoch, session = sessionEpoch;
    const response = await api({ read: 'state', project: pid, after }, null, true);
    const data = response.status === 204 ? null : await response.json();
    if (response.status !== 204 && (!Array.isArray(data?.cards) || !Array.isArray(data?.runs)))
      throw Error('项目状态不完整，请刷新后核对。');
    // Only state replies (including 204) issue a token. Detail requests must never rotate it.
    const fresh = response.headers.get('X-AW-Token');
    if (fresh && !stopped && key === stateRequest && epoch === projectEpoch && session === sessionEpoch) {
      token = fresh;
      for (const ready of sessionWaiters) ready();
    }
    return data;
  }
  function renewToken() {
    if (!handshake) {
      token = '';
      const attempt = readState(project(), '').catch(() => {}).finally(() => {
        if (handshake === attempt) handshake = null;
      });
      handshake = attempt;
    }
    return handshake;
  }
  function get(read, extra = {}) {
    if (pmic && (read === 'localSkills' || read === 'skill')) return api({ read, ...extra });
    return api({ read, project: project(), ...extra });
  }
  function post(d, signal, opts) {
    if (sessionExpired) throw Error(loginHint);
    if (renderFailed || renderedEpoch !== projectEpoch || stopped) throw Error(projectHint);
    if (offline || !token) throw Error('未连接工作台，请先刷新。');
    return api({}, d, false, typeof signal === 'number' ? AbortSignal.timeout(signal) : signal, opts);
  }
  function bgPost(payload, signal) {
    if (stopped) throw Error('会话已结束');
    // api/requestCore sends JSON with the current X-AW-Token. The job owns its project ID.
    return api({}, payload, false, signal, { detachSession: true });
  }
  function mutation(d, rid = uid()) {
    if (projectReadOnly() && d.library !== 'personal' && d.targetLibrary !== 'personal' &&
        !(['revise', 'retire'].includes(d.action) && cardLibrary(card(d.id)) === 'personal') &&
        !['collabSync', 'collabPause', 'archiveAndDeleteProject'].includes(d.action)) throw Error(readOnlyHint);
    return post({ projectId: project(), ...d, requestId: rid });
  }
  async function file(read, args = {}) {
    const res = await api({ read, project: project(), ...args }, null, true),
      blob = await res.blob();
    if (locked) return;
    const disposition = res.headers.get('content-disposition') || '';
    const encoded = disposition.match(/(?:^|;)\s*filename\*\s*=\s*UTF-8''([^;\r\n]+)/i);
    const clean = (name) => name.replace(/[<>:"/\\|?*\x00-\x1f]/g, '').replace(/^[.\s]+|[.\s]+$/g, '');
    let name = '';
    if (encoded) {
      try { name = clean(decodeURIComponent(encoded[1])); }
      catch { /* A malformed filename* may still have a quoted fallback. */ }
    }
    if (!name) name = clean(disposition.match(/(?:^|;)\s*filename\s*=\s*"([^"\r\n]+)"/i)?.[1] || '');
    downloadBlob(blob, name || 'AW-交付.' + (read === 'page' ? 'html' : 'zip'));
  }
  function downloadBlob(blob, name) {
    const link = document.createElement('a');
    link.download = name;
    link.href = URL.createObjectURL(blob);
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(link.href), 20000);
  }
  let companion = null, sheetSource = null;
  function readerRange(pane) {
    const selection = window.getSelection();
    if (!pane || !selection?.rangeCount || selection.isCollapsed) return null;
    const range = selection.getRangeAt(0);
    // A textarea's own selected characters are not a selection in the report.
    return !range.collapsed && range.intersectsNode(pane) && range.toString() ? range : null;
  }
  function readerDelivery(stepId) {
    const pane = $('flowReader');
    const delivery = pane?.querySelector('.task-block[data-step="' + CSS.escape(stepId) +
      '"] > [data-result-step="' + CSS.escape(stepId) + '"][data-result-version]');
    // A pending poll may have superseded the selected text before the reader can repaint.
    if (delivery && pane.pendingRun) {
      const step = pane.pendingRun.steps.find((s) => s.id === stepId);
      const latest = step?.history.findLast((entry) => entry.kind === 'result');
      if (latest?.version !== Number(delivery.dataset.resultVersion)) return null;
    }
    return delivery;
  }
  function revealDockContext() {
    if (companion) {
      // Switching to a shorter pane can leave the deliverable below its sticky footer.
      const main = $('panelForm').querySelector('.dialog-main');
      const context = pmic ? '.is-acting > :is([data-result-step], pre.word:not([hidden]))' : '.is-acting > pre.word';
      main.querySelector(context + ', [data-clamp-key^="card:"]')?.scrollIntoView({ block: 'nearest' });
      $('subPanel').querySelector('textarea')?.scrollIntoView({ block: 'nearest' });
    } else if ($('panel').classList.contains('is-docked')) {
      if (pmic && $('panelForm')?.classList.contains('run-companion')) {
        const pane = $('flowReader'), selection = readerRange(pane);
        if (selection && pane.contains(selection.commonAncestorContainer)) {
          const box = pane.getBoundingClientRect(), passage = selection.getBoundingClientRect();
          if (passage.top < box.top || passage.bottom > box.bottom)
            pane.scrollTop += passage.top - box.top - Math.max(0, (box.height - passage.height) / 2);
          return;
        }
        const report = pane?.querySelector('.is-acting[open] > :is([data-result-step], pre.word:not([hidden]))');
        (report || pane?.querySelector('.is-acting > summary'))?.scrollIntoView({ block: 'nearest' });
        return;
      }
      sheetSource?.scrollIntoView({ block: 'nearest' });
    }
  }
  window.addEventListener('resize', revealDockContext);
  function dockPills(standalone = false) {
    const positions = standalone ? [...dockPositions, ['center', '▢ 居中']] : dockPositions;
    return '<div class="dock-tools" role="group" aria-label="填写面板位置">' + positions.map(([k, label]) =>
      btn('setSubDock', label, k, 'dock-pill' + (subDock === k ? ' sel' : ''), `aria-pressed="${subDock === k}"`)
    ).join('') + '</div>';
  }
  function setSubDock(dock) {
    const dialog = $('panel');
    if (!dialog.open || !dialog.dataset.subdock || (!validDock(dock) && (companion || dock !== 'center'))) return;
    if (dock !== 'center') {
      subDock = dock;
      try { localStorage.setItem('aw.subdock', dock); } catch {}
    }
    dialog.dataset.subdock = dock;
    dialog.classList.toggle('is-docked', !companion && dock !== 'center');
    for (const pill of dialog.querySelectorAll('.dock-pill')) {
      const selected = pill.dataset.key === dock;
      pill.classList.toggle('sel', selected);
      pill.setAttribute('aria-pressed', String(selected));
    }
    revealDockContext();
    scheduleClamps();
  }
  function feedbackTools(scope, target) {
    for (const input of scope.querySelectorAll('textarea[maxlength],input[maxlength]')) {
      if (!input.nextElementSibling?.matches('.aw-count, .cr-count')) countField(input, input.name === 'title');
    }
    const textarea = (target && scope.querySelector('textarea[name="' + CSS.escape(target) + '"]')) ||
      scope.querySelector(scope.id === 'subPanel' ? 'textarea' : 'textarea[name=note],textarea[name=reason]');
    if (!textarea) return;
    const toolbar = document.createElement('div');
    toolbar.className = 'quote-tools';
    toolbar.innerHTML = btn('quoteSelection', '＋ 引用选中原文', textarea.name, 'secondary mini') +
      '<small class="muted">可在报告中划选文字一键带入</small>';
    toolbar.querySelector('[data-do=quoteSelection]').addEventListener('mousedown', (e) => e.preventDefault());
    (textarea.closest('.form-group') || textarea).before(toolbar);
  }
  function quoteSelection(target, replaceAll = false) {
    const scope = companion ? $('subPanel') : $('panelForm');
    // Proposal forms have several textareas before the review note.
    const textarea = scope.querySelector('textarea[name="' + CSS.escape(target || 'note') + '"]') ||
      scope.querySelector('textarea');
    if (!textarea) return;
    const selection = window.getSelection?.(), sel = String(selection || '').trim();
    if (!sel) return toast('请先在报告或页面中划选需要引用的文字。');
    const archText = scope.matches('.arch-distill, .run-companion') && textarea.name === 'text';
    const excerpt = textarea.name === 'excerpt' || archText, value = textarea.value;
    let start = replaceAll ? 0 : textarea.selectionStart, end = replaceAll ? value.length : textarea.selectionEnd;
    let changeVersion = false;
    if (pmic && scope.classList.contains('run-companion')) {
      const delivery = readerDelivery(scope.dataset.stepId);
      if (!delivery?.contains(selection.anchorNode) || !delivery.contains(selection.focusNode))
        return toast('请仅在当前步骤的交付正文中划选，不能跨步骤或引用历史版本。', true);
      if (delivery.dataset.resultVersion !== scope.dataset.stepVersion) {
        // Explicitly replacing the whole excerpt also discards all old source text.
        if (!archText || (value.trim() && (start !== 0 || end !== value.length)))
          return toast('交付版本已变化，不能混合引用。请先清空旧摘录或重新打开面板。', true);
        changeVersion = true;
      }
    }
    const append = excerpt && start === end;
    if (append) start = end = value.length;
    const prefix = (!excerpt || append) && start && value[start - 1] !== '\n' ? '\n' : '';
    const limit = textarea.maxLength > 0 ? textarea.maxLength : 12000;
    const available = limit - value.length + (end - start) - prefix.length;
    if (archText && sel.length > available) return tell('选文超过剩余字数，请缩短选文后再引用。');
    const text = excerpt ? short(sel, Infinity, available, '') : `针对「${short(sel, 320)}」：`;
    if (!text || text.length > available) return tell('剩余字数不足，请缩短选文或精简已填内容。');
    if (changeVersion) {
      textarea.value = '';
      textarea.dispatchEvent(new Event('input', { bubbles: true }));
      start = end = 0;
    }
    textarea.setRangeText(prefix + text, start, end, 'end');
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
    textarea.focus();
  }
  function resetDock(dialog) {
    dialog.classList.remove('is-docked', 'has-subpanel');
    delete dialog.dataset.subdock;
    $('nav').inert = false;
  }
  function modal(title, body, submitLabel = '', action = null, large = false, opts = {}) {
    setMenu(false);
    const dialog = $('panel');
    if (dialog.open) close();
    const runStep = pmic && !viewing && page === 'flow' && $('flowReader') && opts.stepId;
    if (runStep) opts = { ...opts, dockable: true };
    const serial = ++modalSerial;
    resetDock(dialog);
    dialog.classList.toggle('large', large);
    const caption = title.length > 24 ? '<div>' + clamp(title, 'caption:' + serial, 2, 'h2', '') + '</div>' : '<h2>' + h(title) + '</h2>';
    const dockTools = opts.dockable ? dockPills(!runStep) : '';
    $('panelBody').innerHTML =
      `<form id="panelForm"><div class="dialog-workspace">
        <div class="dialog-main">
          <div class="caption row">${caption}<div class="caption-tools">${dockTools}${btn('close', '✕', '', 'plain', 'aria-label="关闭"')}</div></div>
          <div class="inside stack">${body}</div>
          <div class="actions"><span role="alert" id="panelError"></span>${btn('close', submitLabel ? '取消' : '关闭', '', 'ghost')}${submitLabel ? `<button id="confirmAction" class="primary" type="submit">${h(submitLabel)}</button>` : ''}</div>
        </div>
        <aside id="subPanel" class="sub-panel" aria-label="伴随填写面板" hidden></aside>
      </div></form>`;
    const form = $('panelForm');
    const sub = $('subPanel');
    bindProject(form);
    if (form.elements.title) countField(form.elements.title);
    if (form.elements.projectType) countField(form.elements.name);
    form.addEventListener('input', (e) => {
      if (!sub.hidden && sub.contains(e.target)) sub.dataset.unsaved = form.dataset.unsaved = '1';
      // A file selection is provisional. Its accepted preview marks the form dirty.
      if (action && e.target.name !== 'theme' && e.target.matches('input:not([data-doc-upload="project"]),textarea,select'))
        form.dataset.unsaved = '1';
    });
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const submitAction = sub.hidden ? action : companion?.action;
      if (!submitAction || form.dataset.busy || (form.dataset.ingesting && !docIngestTasks.has(form))) return;
      if (serial !== modalSerial || !dialog.open || !boundToProject(form)) return tell(projectHint);
      if (!sub.hidden && ![...sub.querySelectorAll('input,textarea,select')].every((el) => el.reportValidity())) return;
      const scope = sub.hidden ? form : sub;
      const submit = $('confirmAction');
      submit.disabled = true;
      form.dataset.busy = '1';
      // The dock leaves the report selectable, but guardSheet would swallow navigation
      // between confirmation and the save receipt. Expose that busy state to the menu.
      if (opts.dockable) $('nav').inert = true;
      scope.inert = true;
      $('panelError').textContent = '';
      try {
        await submitAction(new FormData(form), form, ev.submitter);
      } catch (e) {
        if (serial === modalSerial) tell(e.message || '保存结果不明，请核对记录。');
      } finally {
        if (opts.dockable && serial === modalSerial) $('nav').inert = false;
        if (form.isConnected) {
          submit.disabled = false;
          scope.inert = false;
          delete form.dataset.busy;
        }
      }
    };
    if (opts.dockable) {
      if (runStep) {
        form.classList.add('run-companion');
        form.dataset.stepId = runStep;
        form.dataset.stepVersion = readerDelivery(runStep)?.dataset.resultVersion || '';
        form.querySelectorAll('.dock-pill').forEach((pill) => pill.addEventListener('mousedown', (e) => {
          if (readerRange($('flowReader'))) e.preventDefault();
        }));
        $('flowReader').querySelector('.task-block[data-step="' + CSS.escape(runStep) + '"]')?.classList.add('is-acting');
      }
      feedbackTools(form, opts.quoteTarget);
      sheetSource = document.activeElement?.closest('[data-card], [data-demand], [data-proposal]');
      dialog.classList.add('is-docked');
      dialog.dataset.subdock = subDock;
      // showModal() makes page text inert. Keep it selectable while guarding background actions.
      dialog.show();
      revealDockContext();
    } else dialog.showModal();
    dialog.scrollTop = 0;
    return form;
  }
  function readingPanel() {
    const form = $('panelForm');
    return $('panel').open && (form?.dataset.runid || form?.dataset.cardid);
  }
  function subModal(title, body, submitLabel, subAction, { stepId = '', quoteTarget = '' } = {}) {
    if (!readingPanel()) return modal(title, body, submitLabel, subAction, false, { dockable: true, quoteTarget, stepId });
    const dialog = $('panel'), form = $('panelForm'), main = form.querySelector('.dialog-main'), sub = $('subPanel');
    if (form.dataset.busy || (!sub.hidden && !closeSubPanel())) return null;
    openIntent++;
    companion = { action: subAction, stepId, scroll: dialog.scrollTop, trigger: document.activeElement };
    // Keep selection hints in the native dialog's top layer.
    dialog.append($('toast'));
    sub.innerHTML = `<div class="sub-caption"><h3>${h(title)}</h3>${dockPills()}</div>
      <div class="sub-inside stack">${body}</div>
      <div class="sub-actions">${btn('closeSubPanel', '收起', '', 'ghost')}
        <button id="confirmAction" class="primary" type="submit">${h(submitLabel)}</button></div>`;
    const error = $('panelError');
    error.textContent = '';
    sub.querySelector('.sub-actions').prepend(error);
    feedbackTools(sub, quoteTarget);
    form.noValidate = true;
    sub.hidden = false;
    sub.scrollTop = 0;
    dialog.classList.add('has-subpanel', 'large');
    dialog.dataset.subdock = subDock;
    dialog.scrollTop = 0;
    main.scrollTop = companion.scroll;
    main.querySelector('.is-acting')?.classList.remove('is-acting');
    const step = stepId && main.querySelector((pmic ? '.task-block' : '') + '[data-step="' + CSS.escape(stepId) + '"]');
    if (step) {
      step.open = true;
      step.classList.add('is-acting');
      step.scrollIntoView({ block: 'nearest' });
    }
    revealDockContext();
    companion.initialScroll = main.scrollTop;
    scheduleClamps();
    return form;
  }
  function closeSubPanel(force = false) {
    if (!companion) return true;
    const dialog = $('panel'), form = $('panelForm'), main = form.querySelector('.dialog-main'), sub = $('subPanel');
    if (!force && (form.dataset.busy || (sub.dataset.unsaved === '1' && !confirm('放弃这次尚未提交的编辑？')))) return false;
    const scroll = main.scrollTop === companion.initialScroll ? companion.scroll : main.scrollTop;
    const error = $('panelError');
    error.textContent = '';
    main.querySelector(':scope > .actions').prepend(error);
    dialog.after($('toast'));
    main.querySelector('.is-acting')?.classList.remove('is-acting');
    if (sub.contains(document.activeElement)) companion.trigger?.focus({ preventScroll: true });
    sub.hidden = true;
    sub.replaceChildren();
    delete sub.dataset.unsaved;
    delete form.dataset.unsaved;
    // The next action in the same reading dialog needs its own idempotency key.
    delete form.dataset.rid;
    form.noValidate = false;
    companion = null;
    resetDock(dialog);
    dialog.classList.toggle('large', !!form.dataset.runid);
    dialog.scrollTop = scroll;
    scheduleClamps();
    return true;
  }
  function discardPanel() {
    const form = $('panelForm');
    return !form?.dataset.busy && !form?.dataset.ingesting &&
      (!form?.dataset.unsaved || confirm('放弃这次尚未提交的编辑？'));
  }
  function clearSensitiveInputs() {
    team.cancelInvite();
    for (const input of $('panelBody').querySelectorAll('input[type=password], #teamCode')) input.value = '';
  }
  function close() {
    modalSerial++;
    if (!$('panel').open) return;
    closeSubPanel(true);
    if (pmic) $('flowReader')?.querySelector('.is-acting')?.classList.remove('is-acting');
    sheetSource = null;
    resetDock($('panel'));
    clearSensitiveInputs();
    if ($('panelForm')?.dataset.runid && $('choiceSpot')) renderInbox();
    $('panel').close();
    if (pendingRender && !renderFailed && !isWriting()) render();
    else flushFlowPendingRender();
  }

  function modelLabel(profile, compact = false) {
    if (!profile) return '';
    return [
      profile.provider === 'gemini' ? 'Gemini' : 'Codex',
      profile.model === 'default' ? 'CLI 默认模型' : profile.model,
      !compact && profile.effort, !compact && profile.provider === 'codex' ? profile.tier : '',
    ].filter(Boolean).join(' · ');
  }
  function pmicModelText(text) {
    const parts = String(text || '').split(/\s*·\s*/);
    const labels = { low: '低', medium: '中', high: '高', xhigh: '极高', priority: '优先响应', default: '标准队列' };
    return parts.map((part, i) => i >= 2 && Object.hasOwn(labels, part) ? labels[part] : part).join(' · ');
  }
  function routeRow(level, key, title, values, brief = '') {
    const global = level === 'global';
    const select = (k, text, choices) =>
      `<label class="form-group"><span>${text}</span><select data-setting="${k}" aria-label="${h(title + ' ' + text)}">
      ${global ? '' : option('', pmic ? '继承全局' : '继承上级', values[k] || '')}
      ${choices.map(([v, label]) => option(v, label, values[k])).join('')}</select></label>`;
    const locked = state.modelPresets[values.provider] || Object.values(state.modelPresets).flat();
    const preset = values.model && !locked.includes(values.model) ? 'custom' : values.model;
    const models = [
      ...locked.map((id) => [id, id === 'default' ? 'CLI 默认模型' : id]),
      ['custom', '自定义标识…'],
    ];
    const modelSelect = select('model', '模型', models);
    const subtitle = pmic
      ? `<small class="route-brief">${global ? '所有未单独指定的芯片研发岗位均使用此配置' : h(brief)}</small>`
      : global ? '<small>未覆盖的岗位均使用此设置</small>' : '';
    return `<div class="route-row" data-level="${level}" data-route="${h(key)}">
      <div class="route-name"><b>${h(title)}</b>${subtitle}${global ? '' :
        btn('inheritRoute', '全部继承', '', 'plain mini')}</div>
      ${select('provider', '通道', [['codex', 'Codex CLI'], ['gemini', 'Gemini API']])}
      <div class="route-model">${modelSelect}
        <input data-setting="custom" placeholder="输入模型标识" maxlength="80" spellcheck="false"
          aria-label="${h(title)} 自定义模型" autocomplete="off" value="${preset === 'custom' ? h(values.model) : ''}"
          ${preset === 'custom' ? '' : 'hidden'}></div>
      ${select('effort', '推理强度', pmic ? [['low', '低'], ['medium', '中'], ['high', '高'], ['xhigh', '极高']] :
        [['low', '低 · low'], ['medium', '中 · medium'], ['high', '高 · high'], ['xhigh', '极高 · xhigh']])}
      ${select('tier', 'Codex 档位', pmic ? [['priority', '优先响应'], ['default', '标准队列']] : [['priority', 'priority'], ['default', 'default']])}
    </div>`;
  }
  function syncRoute(row, changed = '') {
    const get = (key) => row.querySelector('[data-setting="' + key + '"]');
    const channel = get('provider'), model = get('model'), custom = get('custom');
    const global = row.dataset.level === 'global';
    if (changed === 'provider') {
      const items = state.modelPresets[channel.value] || Object.values(state.modelPresets).flat();
      model.innerHTML = (global ? '' : option('', pmic ? '继承全局' : '继承上级', '')) +
        items.map((s) => option(s, s === 'default' ? 'CLI 默认模型' : s)).join('') +
        option('custom', '自定义标识…');
      model.value = channel.value ? items[0] : '';
      custom.value = '';
    }
    if (changed === 'model' && model.value && model.value !== 'custom') {
      channel.value = state.modelPresets.gemini.includes(model.value) ? 'gemini' : 'codex';
    }
    custom.hidden = model.value !== 'custom';
    get('tier').disabled = channel.value === 'gemini';
    // A saved Codex tier can still apply to a child of a Gemini default.
    if (get('tier').disabled && (!pmic || changed === 'provider' || changed === 'model'))
      get('tier').value = global ? 'default' : '';
    row.classList.toggle('is-set', global || [...row.querySelectorAll('select')].some((s) => s.value));
  }
  function keyStatus(status) {
    if (status.vaultCorrupt || (status.vaultPresent && status.source === 'none'))
      return '本机密钥无法读取，请重新保存或清除。';
    if (status.source === 'dpapi' || status.source === 'vault') return '已配置 · 当前 Windows 用户加密保存';
    return status.source === 'env' ? '已配置 · 环境变量' : '未配置';
  }
  const canClearKey = (g) => g.source === 'dpapi' || g.source === 'vault' || g.vaultPresent || g.vaultCorrupt;
  // Routing contains nested records. Reordering their keys is not a configuration change.
  function sameRouting(a, b) {
    if (a === b) return true;
    if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every((k) => Object.hasOwn(b, k) && sameRouting(a[k], b[k]));
  }
  async function changeProviderKey(clear) {
    const form = $('panelForm'), input = $('providerKey');
    if (!input || !form || form.dataset.busy) return;
    if (!boundToProject(form)) throw Error(projectHint);
    if (clear && !confirm('清除本机保存的 Gemini 密钥？如有环境变量将自动回退。')) return;
    if (!clear && !input.value) throw Error('请先填写 Gemini API Key。');
    const current = guardUI(), fields = clear ? { clear: true } : { apiKey: input.value };
    clearSensitiveInputs();
    form.dataset.busy = '1';
    form.inert = true;
    $('panelError').textContent = '';
    try {
      const request = post({ action: 'saveProviderKey', provider: 'gemini', ...fields });
      delete fields.apiKey;
      const result = await request;
      if (!current()) return;
      state.providers.gemini = result.gemini;
      $('keyStatus').textContent = keyStatus(result.gemini);
      $('clearProviderKey').disabled = !canClearKey(result.gemini);
      $('keyNotice').textContent = clear ? '已清除本机密钥。' : '已加密保存。仅显示配置状态。';
      if (pmic) {
        form.querySelector('[data-gemini-status]').innerHTML = pmicGeminiTag(result.gemini);
        syncPmicGroups(form);
      }
      if (!form.dataset.routeDirty) delete form.dataset.unsaved;
      // The key operation has committed. Do not keep the inputs inert while the
      // independent project poll refreshes its cursor.
      void refresh();
    } finally {
      delete fields.apiKey;
      delete form.dataset.busy;
      form.inert = false;
    }
  }
  const skillLibraryButton = (label = '🧩 模型技能库', style = 'secondary') =>
    pmic ? btn('openSkillLibrary', label, '', style, 'data-open-skills') : '';
  function skillScope(skill) {
    return skill.roles?.length ? skill.roles.map((id) => role(id).role).join('、') : '全部 AI 员工';
  }
  function skillList(skills) {
    return `<div class="row"><h3>库中技能 · ${skills.length}</h3>
      <small class="muted">已启用 ${skills.filter((s) => s.enabled).length} 项</small></div>` +
      (skills.map((s) => `<article class="skill-item">
        <div><div class="hgroup"><strong>${h(s.name)}</strong>
          ${tag(s.enabled ? '已启用' : '已停用', s.enabled ? 'ok' : '')}
          <small class="muted">R${h(s.rev)} · ${h(s.chars)} 字 · ${s.refFiles?.length || 0} 份参考文件</small></div>
          <p>${h(s.description)}</p><small class="muted">适用岗位 · ${h(skillScope(s))}</small></div>
        <div class="buttonbar">
          ${btn('editSkill', '编辑', s.id, 'mini', `data-edit-skill="${h(s.id)}"`)}
          ${btn('toggleSkill', s.enabled ? '停用' : '启用', s.id, 'mini secondary',
            `data-toggle-skill="${h(s.id)}" data-enabled="${!s.enabled}"`)}
          ${btn('deleteSkill', '删除', s.id, 'mini danger', `data-delete-skill="${h(s.id)}"`)}
        </div></article>`).join('') || empty('还没有全局技能', '导入 SKILL.md、接入本机技能，或新建一项。'));
  }
  function openSkillLibrary(message = '') {
    rememberTask();
    const skills = state.skills || [];
    const form = modal('全局模型技能库', `
      <div class="skill-intro">
        <p>此库由本机所有项目共用。启用后，适用岗位可将技能内容和参考文件发给所选模型。请先核对外发范围。</p>
        <div class="buttonbar">
          <label for="skillImport" class="doc-upload-btn" tabindex="0">📂 导入原生 SKILL.md / 技能包 (.md / .zip)</label>
          <input type="file" id="skillImport" accept=".md,.zip" hidden>
          ${pmic ? btn('openExternalLibrary', '📁 选技能库文件夹批量识别', 'skills', 'secondary') : ''}
          ${btn('scanSkills', '🔍 扫描本机已装技能', '', 'secondary')}
          ${btn('newSkill', '＋ 新建原生技能', '', 'primary')}
        </div>
        <small class="muted">文件上限 2 MiB，技能包可包含 SKILL.md 和 references/。导入同名技能会更新版本。修改、停用或删除后，在途作业将无法再调用原版本。</small>
      </div>
      <div id="skillStatus" role="status" class="mint">${h(message)}</div>
      <section id="localSkills" hidden></section>
      <section id="skillList">${skillList(skills)}</section>`, '', null, true);
    // Polls may refresh state.skills without repainting this open dialog.
    form.displayedSkills = skills;
    $('skillImport').onchange = ({ target }) => {
      const file = target.files[0];
      target.value = '';
      if (file) return skillAction('importSkill', '', form, { file });
    };
  }
  function skillTarget(skill) {
    if (!skill?.id) return {};
    return { id: skill.id, ...(Number.isInteger(skill.rev) ? { expectedRev: skill.rev } : {}) };
  }
  function skillEditor(s = {}) {
    const roles = state.roles.map((w) => flowChoice('roles', w.id, s.roles?.includes(w.id), w.name + ' · ' + w.role));
    const refs = (s.references || []).map((item) => tag(item.path + ' · ' + item.chars + ' 字'));
    modal(s.id ? '编辑原生技能' : '新建原生技能', `
      <div class="skill-meta">
        ${field('技能名称', 'name', s.name, 64, '如 pmic-review', 0, true)}
        ${check('enabled', '启用技能', s.enabled ?? true)}
      </div>
      ${field('说明 · 何时调用', 'description', s.description, 600, '描述适用的任务和使用条件', 2, true)}
      <fieldset class="skill-roles"><legend>适用岗位 · 不勾选时适用于全部 AI 员工</legend>
        <div>${roles.join('')}</div></fieldset>
      ${field('SKILL.md 正文 · Markdown', 'body', s.body ?? s.markdown, 48000, '填写操作步骤、核验要求与参考资料。', 12, true)}
      ${refs.length ? `<div class="hgroup">参考文件${refs.join('')}</div>` : ''}
      <small class="muted">名称和说明由上方字段生成。请勿填写密钥、本机路径或未授权外发的内容。</small>`,
    '保存技能', async (fd, form) => {
      const active = guardUI();
      const payload = { action: 'saveSkill', ...skillTarget(s), name: fd.get('name').trim(),
        description: fd.get('description').trim(), body: fd.get('body'), roles: fd.getAll('roles'),
        enabled: fd.has('enabled') };
      const payloadJson = JSON.stringify(payload);
      if (form.dataset.ridPayload !== payloadJson) {
        form.dataset.ridPayload = payloadJson;
        form.dataset.rid = uid();
      }
      const { skill } = await post({ ...payload, requestId: form.dataset.rid });
      if (!active()) return;
      const synced = await refresh(project(), true, true);
      if (active()) openSkillLibrary(`已保存 ${skill.name}${synced ? '' : '，请刷新核对技能列表'}`);
    }, true);
  }
  async function skillAction(action, key, form, { file, enabled } = {}) {
    if (!pmic || form.dataset.busy || !$('skillList') || !boundToProject(form)) return;
    const active = guardUI(true), status = $('skillStatus');
    const item = form.displayedSkills.find((s) => s.id === key);
    if (action === 'deleteSkill' && (!item || !confirm(`从所有项目共用的技能库删除「${item.name}」及其参考文件？`))) return;
    $('panelError').textContent = '';
    form.dataset.busy = '1';
    form.inert = true;
    status.textContent = action === 'scanSkills' ? '正在扫描本机技能…' : '正在处理…';
    try {
      if (action === 'scanSkills') {
        const { items } = await get('localSkills');
        if (!active()) return;
        const box = $('localSkills');
        box.hidden = false;
        box.innerHTML = `<h3>本机已装技能 · ${items.length}</h3>` +
          (items.map((s) => `<article class="skill-item">
            <div><strong>${h(s.name)}</strong><p>${h(s.description)}</p>
            <small class="muted">${h(s.label)} · ${h(s.refCount)} 份参考文件</small></div>
            ${btn('importLocalSkill', s.installedId ? '更新已接入技能' : '接入技能库', s.key, 'mini secondary')}
          </article>`).join('') || '<p class="muted">未找到可接入的本机技能。</p>');
        status.textContent = '扫描完成，仅在接入后写入技能库。';
        return;
      }
      if (action === 'editSkill') {
        const { skill } = await get('skill', { id: key });
        if (active()) skillEditor(skill);
        return;
      }
      let payload;
      if (action === 'importSkill') {
        if (file.size > 2 * 1024 * 1024) throw Error('技能文件超过 2 MiB 上限，请精简后重新导入。');
        payload = { fileName: file.name, contentBase64: await readFileBase64(file) };
      } else if (action === 'importLocalSkill') payload = { key };
      else {
        if (!item) throw Error('技能列表已变化，请刷新后重试。');
        payload = skillTarget(item);
        if (action === 'toggleSkill') payload.enabled = enabled === 'true';
      }
      if (!active()) return;
      const result = await post({ action, ...payload, requestId: uid() });
      if (!active()) return;
      const synced = await refresh(project(), true, true);
      if (!active()) return;
      form.displayedSkills = state.skills || [];
      $('skillList').innerHTML = skillList(form.displayedSkills);
      $('localSkills').hidden = true;
      status.textContent = (result.skill ? '已更新 ' + result.skill.name : '技能已删除') +
        (synced ? '' : '，请刷新核对技能列表');
    } catch (e) {
      if (active()) { status.textContent = ''; tell(e.message); }
    } finally {
      delete form.dataset.busy;
      form.inert = false;
    }
  }
  function externalFileBatches(files, skipped) {
    const MiB = 1024 * 1024, groups = new Map(), extensions = docTypes.split(',');
    const relative = (file) => file.webkitRelativePath || file.name;
    const normalized = (file) => relative(file).replaceAll('\\', '/').toLowerCase();
    const manifests = new Set();
    for (const file of files) {
      const path = normalized(file);
      if (/(^|\/)(skill\.md|archive_manifest\.json|knowledge\.json)$/.test(path)) manifests.add(path);
    }
    // A Skill and its references must be inspected together. The local endpoint
    // accepts 12 MiB of JSON, so leave room for base64, paths and request fields.
    for (const file of files) {
      const relativePath = relative(file), path = normalized(file);
      let reason = '';
      if (/(^|\/)(\.git|node_modules|__pycache__|\.venv)\//.test(path)) reason = '忽略开发目录';
      else if (!extensions.some((ext) => path.endsWith(ext))) reason = '不支持的格式';
      if (reason) {
        skipped.push({ file: relativePath, reason });
        continue;
      }
      // Archive exports include Markdown copies of the same cards. Keep those
      // copies with the manifest so the parser can suppress duplicates.
      const manifest = path.replace(/(^|\/)(readme_知识存档总览|\d\d_[^/]+)\.md$/, '$1archive_manifest.json');
      const knowledge = path.replace(/(^|\/)(从这里继续|版本与复验|00_项目架构与典型应用拓扑)\.md$/, '$1knowledge.json');
      let group = manifests.has(manifest) ? manifest : manifests.has(knowledge) ? knowledge : path;
      // Match the server's outermost owning Skill, including nested reference paths.
      for (const match of path.matchAll(/(^|\/)references(?=\/)/g)) {
        const skill = path.slice(0, match.index) + match[1] + 'skill.md';
        if (manifests.has(skill)) { group = skill; break; }
      }
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push({ file, relativePath });
    }
    const batches = [];
    let total = 0, count = 0, size = 0;
    for (const group of groups.values()) {
      const bytes = group.reduce((sum, item) => sum + item.file.size, 0);
      const reason = group.some(({ file }) => file.size > 2 * MiB) ? '文件超过 2 MiB，已连同关联文件跳过' :
        count + group.length > 120 ? '超过 120 个文件' : total + bytes > 24 * MiB ? '总计超过 24 MiB' :
        bytes > 8 * MiB ? '关联文件过大，请改用目录路径识别' : '';
      if (reason) {
        for (const item of group) skipped.push({ file: item.relativePath, reason });
        continue;
      }
      if (!batches.length || size + bytes > 8 * MiB) {
        batches.push([]);
        size = 0;
      }
      batches.at(-1).push(...group);
      size += bytes;
      total += bytes;
      count += group.length;
    }
    return batches;
  }
  function externalLibraryTarget(preferTarget) {
    if (!project() || projectReadOnly()) return 'personal';
    if (preferTarget === 'specs' || preferTarget === 'project_specs') return 'project_specs';
    if (preferTarget === 'project_memory' || (preferTarget === 'memory' && libraryFilter === 'project')) return 'project_memory';
    return 'personal';
  }
  function appendExternalInspection(found, data) {
    found.skills.push(...data.skills);
    found.cards.push(...data.cards);
    found.skipped.push(...(data.skipped || []));
    found.aiReady = !!data.aiReady;
    found.aiRouteLabel = data.aiRouteLabel || '';
    // Each inspection starts at DOC-01. Renumber across batches and respect the combined request limits.
    let chars = found.sourceDocs.reduce((sum, doc) => sum + doc.chars, 0);
    for (const { title, originFile, excerpt, provenanceTags } of data.sourceDocs || []) {
      const length = [...excerpt].length;
      if (found.sourceDocs.length >= 24 || length > 4000 || chars + length > 48000) {
        found.skipped.push({ file: originFile, reason: '此摘录未参与归纳，每份最多 4000 字，单次上限为 24 份、48000 字。可分批选择文件。' });
        continue;
      }
      chars += length;
      found.sourceDocs.push({ docId: 'DOC-' + String(found.sourceDocs.length + 1).padStart(2, '0'),
        title, originFile, excerpt, chars: length,
        ...(provenanceTags?.length ? { provenanceTags: [...provenanceTags] } : {}) });
    }
  }
  function externalSkillSlug(skill) {
    return skill.slug || skill.name.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '');
  }
  function mergeExternalSynthesis(found, result) {
    // Preserve native packages and structured cards on every pass, including a retry after fallback.
    const skills = found.skills.filter((s) => !s.aiGenerated);
    const names = new Set(skills.map(externalSkillSlug));
    for (const skill of result.skills) {
      const key = externalSkillSlug(skill);
      if (!key || names.has(key)) continue;
      names.add(key);
      skills.push(skill);
    }
    const cards = found.cards.filter((c) => !c.aiGenerated).concat(result.cards);
    const { source, modelLabel, fallbackReason, skipped } = result;
    return { ...found, skills, cards, synthesis: { source, modelLabel, fallbackReason, skipped } };
  }
  function externalLibraryResults({ skills, cards, skipped: inspectionSkips, sourceDocs, aiRouteLabel, synthesis }, preferTarget) {
    // Replace the last synthesis warnings on retry while preserving the inspection results.
    const skipped = [...inspectionSkips, ...(synthesis?.skipped || [])];
    const target = externalLibraryTarget(preferTarget), canWrite = project() && !projectReadOnly();
    const generated = skills.some((s) => s.aiGenerated);
    const fallback = ['local_fallback', 'local', 'offline'].includes(synthesis?.source);
    const origin = (item, skill = false) => item.aiGenerated
      ? tag((fallback ? '本机规则归纳' : '✨ AI 归纳') + (skill ? '技能' : ''), 'info') : tag('原生/本机提取');
    const aiPanel = sourceDocs?.length ? `<section class="extlib-ai stack compact">
      <div class="row"><h3>AI 智能识别与归纳</h3><b>${sourceDocs.length} 份工程文档摘录</b></div>
      <small>${h(aiRouteLabel || '未配置模型 · 将使用本机规则智能归纳')}</small>
      <p>勾选「仅本机离线归纳」或未配置模型时，仅在本机处理。否则点击归纳即同意仅将脱敏后的文档摘录发送至当前配置模型，提取操作流程、设计约束与经验。</p>
      <details><summary>核对本次归纳的全部脱敏摘录</summary>
        <div class="extlib-excerpts">${sourceDocs.map((d) =>
          `<b>${h(d.docId)} · ${h(d.title)}</b><pre>${h(d.excerpt)}</pre>`).join('')}</div></details>
      ${btn('runAiExternalSynthesize', '✨ 用 AI 自动识别并归纳（知识 + Skill）', '', 'primary')}
      ${synthesis ? note(fallback ? '已用本机规则归纳。' + (synthesis.fallbackReason || '') :
        '已完成 AI 归纳 · ' + (synthesis.modelLabel || aiRouteLabel || '当前模型'), fallback) : ''}
    </section>` : '';
    const destinations = [
      ['personal', '本人跨项目知识库（本机所有项目通用 · 手动授权外发）'],
      ['project_memory', '当前项目 · 模块经验库（待核草稿）'],
      ['project_specs', '当前项目 · 目标与规格基线（待核草稿）'],
    ];
    const list = (name, items, preview) => `<div class="extlib-list">${items.map((item, i) => `<div class="extlib-item">
      <label class="check"><input type="checkbox" name="${name}" value="${i}" checked>
        <span>${preview(item)}</span></label>
      ${name === 'skill' && item.aiGenerated ? `<details><summary>查看生成 SKILL.md 正文</summary><pre>${h(item.markdown)}</pre></details>` : ''}
      ${name === 'card' ? `<details><summary>查看知识卡全文与适用范围</summary>
        <pre>${h(item.body)}</pre><b>适用范围</b><pre>${h(item.scope || '未填写')}</pre></details>` : ''}
    </div>`).join('')}</div>`;
    return `${aiPanel}<div role="status" class="hint">已自动识别：${skills.length} 项 AI 技能包 · ${cards.length} 条工程知识草稿</div>
      ${skipped.length ? `<details class="extlib-skipped"><summary>已跳过 ${skipped.length} 项</summary>
        <ul>${skipped.slice(0, 120).map((s) => `<li>${h(s.file)} · ${h(s.reason)}</li>`).join('')}</ul>
        ${skipped.length > 120 ? '仅列出前 120 项。' : ''}</details>` : ''}
      ${skills.length ? `<section class="stack compact">
        <div class="row"><h3>AI 技能包（SKILL.md）</h3>
          <div class="checks">${check('allSkills', '全选技能', true)}${check('enableSkills',
            generated ? '导入后立即启用（建议先核对 AI 归纳技能正文）' : '导入后立即启用', !generated)}</div></div>
        <small class="muted">同名技能会更新全局版本。启用后，适用岗位可将技能正文和参考文件发给所选模型，请先核对来源及授权。</small>
        ${list('skill', skills, (s) => `<span class="cardline"><b>${h(s.name)}</b>
          ${origin(s, true)}
          ${s.existingRev ? tag('更新已装 R' + s.existingRev, 'warn') : tag('新增技能', 'ok')}
          ${s.synthesizedMeta && !s.aiGenerated ? tag('自动补齐头信息', 'info') : ''}
          <small>${s.refFiles?.length || 0} 份参考文件 · ${h(s.relativeRoot)}</small></span>
          <span>${h(s.description)}</span>`)}
      </section>` : ''}
      ${cards.length ? `<section class="stack compact">
        <div class="row"><h3>工程知识与规格草稿</h3>${check('allCards', '全选知识条目', true)}</div>
        <label class="form-group"><span>知识导入位置</span><select name="targetLibrary">
          ${destinations.map(([id, label]) => `<option value="${id}" ${id === target ? 'selected' : ''}
            ${!canWrite && id !== 'personal' ? 'disabled' : ''}>${label}</option>`).join('')}
        </select></label>
        ${list('card', cards, (c) => `<span class="cardline">${tag(kinds[c.kind] || c.kind, 'info')}${origin(c)}
          <b>${h(c.title)}</b><small>· ${h(c.originFile)}</small></span>
          <span class="extlib-preview">${h(c.body)}</span>`)}
      </section>` : ''}`;
  }
  function registryEntries(type) {
    return (type === 'pdk' ? state.pdkRegistry?.pdkProfiles : state.pdkRegistry?.referenceLibs) || [];
  }
  function pdkRegistryPanel() {
    if (!pmic) return '';
    const button = (label, action, type = '', id = '') =>
      btn('pdkRegistryAction', label, action, action === 'new' ? 'secondary' : 'ghost mini',
        `data-entry-type="${type}" data-entry-id="${h(id)}"`);
    const column = (type, title, add, hint) => {
      const pdk = type === 'pdk', entries = registryEntries(type);
      const active = entries.filter((e) => !e.archived), archived = entries.filter((e) => e.archived);
      const item = (e) => {
        const label = pdk ? [e.code, e.name].filter(Boolean).join(' · ') : e.name;
        const info = pdk ? [e.node, `${e.rules?.length || 0} 条规则`, `${e.devices?.length || 0} 种器件`]
          : [e.pdkCode, e.lib, e.topCell, `${e.cells?.length || 0} 个单元`];
        return `<article class="pmic-registry-entry stack compact">
          <div class="cardline"><strong>${h(label)}</strong>${tag('R' + (e.rev || 1))}
            ${pdk ? e.visibility === 'model_allowed' ? tag('允许模型使用', 'info') : tag('仅本机', 'warn') : ''}</div>
          <small class="muted">${h(info.filter(Boolean).join(' · '))}</small>
          ${e.archived ? '' : `<div class="buttonbar">${button('编辑', 'edit', type, e.id)}
            ${pdk ? '' : button('重新扫描', 'rescan', type, e.id)}${button('归档', 'archive', type, e.id)}</div>`}
        </article>`;
      };
      return `<section class="panel stack">
        <div class="row"><h3>${h(title)}（${active.length}）</h3>${button(add, 'new', type)}</div>
        <small class="muted">${h(hint)}</small>
        ${active.map(item).join('')}
        ${archived.length ? `<details><summary>已归档（${archived.length}）</summary>${archived.map(item).join('')}</details>` : ''}
      </section>`;
    };
    return `<section id="pdkRegistryPanel" class="pmic-registry-panel stack" aria-label="工艺库与参考设计库">
      <div class="row"><strong>本机全局登记</strong><div class="buttonbar">
        ${button('导入工艺库 JSON', 'import')}${button('导出脱敏 JSON', 'export')}</div></div>
      <div class="pmic-registry-columns">
        ${column('pdk', '工艺库档案', '＋ 新建工艺库', '登记工艺规则和器件表。在项目档案内预览并确认后，才更新项目基线。')}
        ${column('ref', '参考设计库', '＋ 登记参考设计库', '登记可供比对的库与单元清单。跨工艺复用前，请重新核验器件和电气边界。')}
      </div></section>`;
  }
  async function saveRegistry(payload, message, onSaved) {
    const current = guardUI();
    const result = await post({ action: 'saveRegistryEntry', ...payload });
    if (!current()) return;
    if (result.pdkRegistry) state.pdkRegistry = result.pdkRegistry;
    const synced = await refresh(project(), true, true);
    if (!current()) return;
    if ($('panel').open) close();
    toast(message + (synced ? '' : '，请刷新核对'));
    if (onSaved) onSaved(result.entry);
  }
  async function handleRegistryAction(el) {
    if (!pmic) return;
    const { key, entryType, entryId } = el.dataset;
    if (key === 'export') {
      // Only the server's public bundle is exportable. The in-memory registry includes local paths.
      const { bundle } = await post({ action: 'saveRegistryEntry', entryType: 'export' });
      if (!bundle) throw Error('未收到脱敏档案，请重试。');
      downloadBlob(new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' }), 'AW-PDK.json');
      return;
    }
    if (key === 'import') {
      return modal('导入工艺库 JSON', `<label class="form-group"><span>选择工作台导出的脱敏档案</span>
        <input name="bundle" type="file" accept=".json,application/json" required></label>
        ${note('导入到本机全局登记。请核对来源、版本与保密授权。')}`, '确认导入', async (_, form) => {
        const file = form.elements.bundle.files[0];
        if (!file || file.size > 8 * 1024 * 1024) throw Error('请选择不超过 8 MiB 的 JSON 档案。');
        let bundle;
        try { bundle = JSON.parse(await file.text()); }
        catch { throw Error('无法读取 JSON，请检查文件格式。'); }
        if (!boundToProject(form)) return;
        await saveRegistry({ entryType: 'import', bundle }, '已导入工艺库档案');
      });
    }
    if (key === 'new') return openRegistryEditor(entryType);
    const entry = registryEntries(entryType).find((e) => e.id === entryId);
    if (!entry || entry.archived) throw Error('档案已变更，请刷新后核对。');
    if (key === 'archive') {
      if (confirm(`确认归档「${entry.name || entry.code}」？归档后不能再为项目选择此档案。`))
        await saveRegistry({ entryType, entry, archive: true }, '已归档');
      return;
    }
    openRegistryEditor(entryType, entry);
    if (key === 'rescan') $('registryRescan')?.click();
  }
  function openRegistryEditor(type, entry = {}, onSaved = null) {
    if (!pmic) return;
    const pdk = type === 'pdk', name = field('名称', 'name', entry.name, 80, '', 0, true);
    const title = (entry.id ? '编辑' : pdk ? '新建' : '登记') + (pdk ? '工艺库档案' : '参考设计库');
    const visibility = entry.visibility || 'local_only';
    const fields = pdk ? `
      <div class="pmic-registry-fields">
        ${field('工艺代号', 'code', entry.code, 24, '使用 NDA 允许的别名', 0, true)}${name}
        ${field('工艺节点', 'node', entry.node, 80)}
        <label class="form-group"><span>模型可见性</span><select name="visibility">
          ${option('local_only', '仅本机', visibility)}${option('model_allowed', '允许模型使用', visibility)}
        </select></label>
      </div>
      <small class="muted">请遵守 NDA，使用获准的工艺和器件别名。允许模型使用前，核对全部规则与器件参数的外发授权。</small>
      ${field('本机原始文档位置（可选，仅本机）', 'docPath', entry.docPath, 512)}
      <details class="pmic-registry-entry"><summary>从 TXT、MD 或 PDF 离线提取规则草稿</summary>
        <label class="form-group"><span>仅本机提取，不调用模型。请对照原文逐条核验。</span>
          <input type="file" id="registryDocument" accept=".txt,.md,.pdf"></label>
        <div id="registryDrafts" role="status" class="stack compact"></div>
      </details>
      <div class="row"><h3>工艺规则 · 最多 8 条</h3><button type="button" class="secondary mini" data-add="rules">＋ 添加规则</button></div>
      <div id="registryRules" class="stack compact"></div>
      <div class="row"><h3>器件 DC/AC 特征与选型表 · 最多 40 行</h3><button type="button" class="secondary mini" data-add="devices">＋ 添加器件</button></div>
      <details class="pmic-registry-entry"><summary>从单管 DC/AC 扫描表（CSV / TSV / Markdown 表格）批量填入器件特征</summary>
        <label class="form-group"><span>仅本机解析，不调用模型。每次最多 120,000 字，合并后每格最多 240 字。首行须含器件别名（alias），可用 DC特征、AC特征，也可将 gm/Id、Id/W、fT 等分列填写，自动保留列名=值。</span>
          <textarea id="registryDevicePaste" rows="3" placeholder="alias,category,voltageDomain,dcChar,acChar,sizingNote,sourceRef&#10;NM18,低压MOS,1.8 V,&quot;Vth=0.44V, μnCox=215μA/V², gm/Id=15时 Id/W=1.9μA/μm, gm·ro=54&quot;,&quot;fT=16GHz, Cgg/W=1.5fF/μm, AVT=4.2mV·μm&quot;,L=0.5μm,TT 27°C VDS=0.9V"></textarea></label>
        <div class="buttonbar"><button type="button" class="secondary mini" id="parsePdkDeviceTableBtn">解析并追加到器件表</button>
          <small id="registryDevicePasteStatus" role="status" class="muted"></small></div>
      </details>
      <div id="registryDevices" class="stack compact"></div>` : `
      <div class="pmic-registry-fields">${name}
        ${field('原设计工艺代号（可选）', 'pdkCode', entry.pdkCode, 24)}
        <datalist id="registryPdkCodes">${registryEntries('pdk').filter((e) => !e.archived).map((e) => option(e.code, e.name)).join('')}</datalist>
      </div>
      ${field('Cadence 工程目录', 'workspacePath', entry.workspacePath, 512, '包含 cds.lib 或 lib.defs 的目录', 0, true)}
      <div class="pmic-registry-fields">
        ${field('库名', 'lib', entry.lib, 255, '', 0, true)}
        <datalist id="registryLibraryNames"></datalist>
        ${field('顶层单元（可选）', 'topCell', entry.topCell, 255)}
        <datalist id="registryCellNames"></datalist>
      </div>
      ${field('设计摘要', 'summary', entry.summary, 800, '可复用的架构、模块及注意事项', 2)}
      <div class="buttonbar"><button type="button" class="secondary" id="registryRescan">只读扫描库与单元</button>
        <small class="muted">使用当前 Cadence 环境，保存后更新登记清单。</small></div>
      <div id="registryInventory" role="status" class="stack compact"></div>`;
    const form = modal(title, `<div class="pmic-registry-editor stack">${fields}</div>`, '保存档案', async (fd) => {
      const edited = { ...entry, ...readEntry(fd) };
      const live = registryEntries(type).find((e) => e.id === entry.id);
      if (entry.id && (!live || live.archived || live.rev !== entry.rev))
        throw Error('这份档案已有更新，请重新打开并核对。');
      await saveRegistry({ entryType: type, entry: edited }, '档案已保存', onSaved);
    }, true);
    // The user may close the panel while a read is pending. Never populate a replacement form.
    async function read(status, message, run) {
      const current = guardUI(), submit = $('confirmAction'), editor = form.querySelector('.pmic-registry-editor');
      if (editor.inert || form.dataset.busy) return;
      submit.disabled = editor.inert = true;
      status.textContent = message;
      try { await run(() => current() && boundToProject(form)); }
      catch (e) { if (current()) status.textContent = e.message || '读取未完成，请重试。'; }
      finally { submit.disabled = editor.inert = false; }
    }
    const readEntry = pdk ? bindPdkEntry(form, entry, read) : bindReferenceEntry(form, entry, read);
  }
  function bindPdkEntry(form, entry, read) {
    // The editor labels and field keys also work as paste headers, alongside the shorter scan labels.
    const deviceFields = [
      ['alias', '器件别名', '如 NM18 / PM50 / QNPN / RP_HI / CMIM', '器件', 'model', 'device', 'name'],
      ['category', '类别', '如 低压MOS / LDMOS / BJT / 电阻 / 电容', '类型'],
      ['voltageDomain', '电压域', '如 1.8 V / 5 V', '电压', 'vdd'],
      ['maxRatings', '额定耐压与降额', '如 VGS/VDS ≤ 1.98 V', '绝对最大额定值', '额定与降额', '耐压', 'rating'],
      ['dcChar', '简要直流特征 (DC)', '如 Vth=0.45V, μnCox=210μA/V² 或 gm/Id=12时 Id/W=4.2μA/μm, gm·ro=48',
        '简要直流特征', '直流特征', '直流', 'DC特征', 'dc'],
      ['acChar', '简要交流与失配 (AC)', '如 fT=18GHz, Cgg/W=1.6fF/μm, Cgd/W=0.35fF/μm, AVT=4.5mV·μm',
        '简要交流与失配', '交流与失配', '交流特征', '交流', 'AC特征', 'ac'],
      ['onResistance', '导通 / 方块阻值', '功率管 Ron·A 或电阻 Rsh(Ω/□) 与温漂 TC',
        '导通电阻', '导通方块阻', '导通特性与工况', '方块阻值'],
      ['switching', '开关 / 电容密度', '功率管 Qg/Coss 或电容 Carea(fF/μm²) 与底板寄生',
        '开关特性', '开关电容', '电容密度'],
      ['sizingNote', '扫描沟道 L 与尺寸建议', '如 L=0.5μm 扫描基准，推荐 W/L 与指宽范围',
        '尺寸建议', '尺寸模型范围', '沟道与尺寸', '尺寸', 'sizing'],
      ['sourceRef', '来源编号 / 仿真工况', '如 Spectre dc+ac @ TT 27°C VDS=0.9V',
        '来源编号 / 版本', '工况来源', '来源', '出处', '工况', 'source'],
    ];
    // A measurement needs its label even when it is the only column for this field.
    const measurements = {
      dcChar: ['Vth', 'Vth0', 'Vt', 'unCox', 'uCox', 'upCox', 'μnCox', 'μpCox', 'μCox', 'KP', 'KN', 'beta',
        'lambda', 'λ', 'VA', 'Early', 'gm/Id', 'gm_id', 'gmid', 'gmoverid', 'Vdsat', 'Vov', 'V*', 'Vstar',
        'Id/W', 'Jd', 'gm·ro', 'gm*ro', 'gmro', 'Av0', 'gds', 'gds/Id', 'ro', 'VBE', 'dVBE/dT', 'Ic', 'hFE'],
      acChar: ['fT', 'Cgg', 'Cgg/W', 'Cgs', 'Cgs/W', 'Cgd', 'Cgd/W', 'Cdd', 'Cdd/W', 'Cdb', 'Cdb/W',
        'AVT', 'Pelgrom', 'KF', 'flicker'],
      onResistance: ['Ron', 'Ron·A', 'Ron*A', 'RonA', 'RDSon', 'RDS(on)', 'Rsh', 'Rsheet', 'TC', 'TC1', 'TC2'],
      switching: ['Qg', 'Qgd', 'Qgs', 'Qsw', 'Coss', 'Ciss', 'Crss', 'Carea', 'Cmim', 'Cpip', 'Cmom'],
      sizingNote: ['L', 'W', 'W/L', 'Lmin', 'nf', 'fingers', '沟道'],
      maxRatings: ['VDSmax', 'VGSmax', 'BVdss', 'SOA'],
    };
    const containers = { rules: $('registryRules'), devices: $('registryDevices') };
    const limits = { rules: 8, devices: 40 };
    function add(kind, value = {}, destination = containers[kind]) {
      const group = containers[kind], rule = kind === 'rules';
      const count = group.childElementCount + (destination === group ? 0 : destination.childElementCount);
      if (count >= limits[kind]) return tell('已达到行数上限，请先整理现有条目。');
      const row = document.createElement('div');
      row.className = 'pmic-registry-entry stack compact';
      if (rule && value.slotKey) row.dataset.slotKey = value.slotKey;
      row.innerHTML = `<div class="pmic-registry-fields${rule ? ' is-rule' : ''}">${rule ?
        field('规则标题', 'ruleTitle', value.title, 80, '', 0, true) +
        field('规则内容与适用条件', 'ruleBody', value.body, 800, '填写数值、单位、工况与依据', 2, true) :
        deviceFields.map(([key, label, placeholder]) => field(label, key, value[key], 240, placeholder, 0, key === 'alias')).join('')}
        </div><button type="button" class="ghost mini">移除${rule ? '规则' : '器件'}</button>`;
      row.querySelector('button').onclick = () => {
        row.remove();
        form.dataset.unsaved = '1';
      };
      destination.append(row);
      return row;
    }
    for (const button of form.querySelectorAll('[data-add]')) {
      const kind = button.dataset.add;
      const initial = document.createDocumentFragment();
      for (const item of entry[kind] || []) add(kind, item, initial);
      containers[kind].append(initial);
      button.onclick = () => add(kind)?.querySelector('input').focus();
    }
    function deviceTableRows(raw) {
      const cleanCell = (value) => value.replace(/\s+/g, ' ').trim();
      const text = String(raw ?? '').replace(/\r\n?/g, '\n');
      const lines = text.split('\n').filter((line) => line.trim());
      const header = lines[0] || '';
      const divider = /^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$/;
      if (/^\s*\|/.test(header) || (header.includes('|') &&
          (!/[,\t]/.test(header) || (lines.length > 1 && divider.test(lines[1].trim()))))) {
        return lines.map((line) => line.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/)
          .map((cell) => cleanCell(cell).replace(/\\\|/g, '|')))
          .filter((row) => !row.every((cell) => /^:?-+:?$/.test(cell)));
      }
      // Parse whole records so quoted commas, doubled quotes and embedded line breaks stay in one input.
      const delimiter = header.includes('\t') ? '\t' : ',';
      const rows = [];
      let row = [], cell = '', quoted = false;
      for (let i = 0; i <= text.length; i++) {
        const ch = text[i];
        if (quoted) {
          if (ch === undefined) throw Error('引号未闭合，请检查粘贴的器件表。');
          if (ch !== '"') cell += ch;
          else if (text[i + 1] === '"') { cell += '"'; i++; }
          else quoted = false;
        } else if (ch === '"' && !cell.trim()) {
          quoted = true;
        } else if (ch === delimiter || ch === '\n' || ch === undefined) {
          row.push(cleanCell(cell));
          cell = '';
          if (ch !== delimiter) {
            if (row.some(Boolean)) rows.push(row);
            row = [];
          }
        } else cell += ch;
      }
      return rows;
    }
    $('parsePdkDeviceTableBtn').onclick = () => {
      const status = $('registryDevicePasteStatus');
      const raw = $('registryDevicePaste').value;
      if (raw.length > 120000) {
        status.textContent = '粘贴内容超过 120,000 字上限，未追加，请分批粘贴。';
        return;
      }
      let rows;
      try { rows = deviceTableRows(raw); }
      catch (e) { status.textContent = e.message; return; }
      const normalize = (s) => s.normalize('NFKC').toLowerCase().replace(/μ/g, 'u').replace(/[^\p{L}\p{N}*]+/gu, '');
      const keys = new Map();
      for (const [key, label, , ...aliases] of deviceFields) {
        for (const name of [key, label, ...aliases]) keys.set(normalize(name), { key });
        for (const name of measurements[key] || []) keys.set(normalize(name), { key, measurement: true });
      }
      const headers = rows.shift() || [], columns = new Map(), unmapped = [];
      headers.forEach((header, i) => {
        // Preserve exact aliases like RDS(on) and 简要直流特征 (DC) before stripping a unit.
        let match = keys.get(normalize(header)), unit = '';
        if (!match) {
          const suffix = header.match(/(?:\(([^()]+)\)|\[([^\[\]]+)\])$/);
          if (suffix) {
            header = header.slice(0, suffix.index).trim();
            unit = (suffix[1] || suffix[2]).trim();
            match = keys.get(normalize(header));
          }
        }
        if (!match) {
          if (headers[i]) unmapped.push(headers[i]);
          return;
        }
        const { key, measurement } = match;
        if (!columns.has(key)) columns.set(key, []);
        columns.get(key).push({ i, header, measurement, unit });
      });
      const ignored = unmapped.length ? '已忽略未识别列：' + unmapped.join('、') + '。' : '';
      if (columns.get('alias')?.length !== 1) {
        status.textContent = '首行表头须包含一列器件别名（alias）。' + ignored;
        return;
      }
      const aliasIndex = columns.get('alias')[0].i;
      if (rows.some((cells) => cells[aliasIndex] && cells.length > headers.length)) {
        status.textContent = '数据列多于表头，未追加。请核对分隔符，CSV 中含逗号的单元格须用双引号括起。' + ignored;
        return;
      }
      let added = 0, skipped = 0, omittedCap = 0, clipped = false;
      const batch = document.createDocumentFragment();
      for (const cells of rows) {
        if (!cells[aliasIndex]) { skipped++; continue; }
        if (containers.devices.childElementCount + added >= limits.devices) { omittedCap++; continue; }
        const device = {};
        for (const [key, group] of columns) {
          const value = group.map(({ i, header, measurement, unit }) => {
            let val = cells[i] || '';
            if (unit && /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(val)) val += ' ' + unit;
            const assignment = val.match(/^([^=]+)=/);
            const labeled = assignment && normalize(assignment[1]) === normalize(header);
            return val && (measurement || group.length > 1) && !labeled ? header + '=' + val : val;
          }).filter(Boolean).join(', ');
          if (value.length > 240) clipped = true;
          device[key] = short(value, 240, 240, '');
        }
        add('devices', device, batch);
        added++;
      }
      if (added) {
        containers.devices.append(batch);
        form.dataset.unsaved = '1';
      }
      status.textContent = `已追加 ${added} 行器件特征。` +
        (skipped ? `已跳过 ${skipped} 行缺少器件别名的数据。` : '') +
        (clipped ? '超长字段已截断至 240 字，请核对。' : '') +
        (containers.devices.childElementCount >= limits.devices ? `已达 ${limits.devices} 行上限` +
          (omittedCap ? `（其余 ${omittedCap} 行未追加）。` : '。') : '') + ignored;
    };
    const drafts = $('registryDrafts');
    $('registryDocument').onchange = (event) => {
      const file = event.target.files[0];
      if (!file) return drafts.replaceChildren();
      read(drafts, '正在本机提取待核规则…', async (current) => {
        if (!/\.(txt|md|pdf)$/i.test(file.name) || file.size > 8 * 1024 * 1024)
          throw Error('请选择不超过 8 MiB 的 TXT、MD 或 PDF 文档。');
        if (!state.pdkRegistry) throw Error('当前服务不支持工艺库离线提取，请更新工作台。');
        const contentBase64 = await readFileBase64(file);
        if (!current()) return;
        const result = await post({ action: 'ingestDocument', mode: 'cards_only', offlineOnly: true,
          pdkCode: form.elements.code.value.trim(), fileName: file.name, contentBase64 });
        if (!current()) return;
        const rules = (result.candidateCards || []).filter((c) => c.kind === 'rule');
        drafts.innerHTML = verifyList('待人工核对', result.checkNotes) +
          (rules.length ? '' : note('未提取到规则，请检查原文或手动添加。'));
        for (const rule of rules) {
          const preview = document.createElement('div');
          preview.className = 'pmic-registry-entry stack compact';
          preview.innerHTML = `<strong>${h(rule.title)}</strong><span>${h(rule.body)}</span>
            <small class="muted">${h([rule.scope, rule.source].filter(Boolean).join(' · '))}</small>
            <button type="button" class="secondary mini">加入待核规则</button>`;
          const button = preview.querySelector('button');
          button.onclick = () => {
            const row = add('rules', rule);
            if (!row) return;
            const oversized = [...row.querySelectorAll('input, textarea')].filter((el) => el.value.length > el.maxLength);
            for (const el of oversized) countField(el, false, '保存');
            form.dataset.unsaved = '1';
            button.disabled = true;
            button.textContent = '已加入';
            (oversized[0] || row.querySelector('textarea')).focus();
          };
          drafts.append(preview);
        }
      });
    };
    return (fd) => {
      const rules = [...containers.rules.children].map((row) => {
        const title = row.querySelector('input').value.trim(), body = row.querySelector('textarea').value.trim();
        if (!title || !body || title.length > 80 || body.length > 800) throw Error('请核对规则标题（1～80 字）和内容（1～800 字）。');
        return { slotKey: row.dataset.slotKey, title, body };
      });
      // Retain the slot identity of every surviving rule, including after removing a preceding row.
      let n = 1;
      for (const rule of rules) if (!rule.slotKey) {
        while (rules.some((r) => r.slotKey === 'rule_' + n)) n++;
        rule.slotKey = 'rule_' + n++;
      }
      const devices = [...containers.devices.children].map((row) =>
        Object.fromEntries([...row.querySelectorAll('input')].map((input) => [input.name, input.value.trim()])));
      return { code: fd.get('code').trim(), name: fd.get('name').trim(), node: fd.get('node').trim(),
        visibility: fd.get('visibility'), docPath: fd.get('docPath').trim(), rules, devices };
    };
  }
  // Read every page from the same snapshot for both the cut-in wizard and the reference editor.
  async function registryScan(workspacePath, lib = '', current = () => true) {
    const scan = (extra) => post({ action: 'scanCadenceProject', fullInventory: true, limit: 200,
      workspacePath, ...(lib ? { lib } : {}), ...extra });
    const first = await scan({ offset: 0 });
    if (!current()) return null;
    const cells = first.cells || (first.libraries || []).flatMap((library) =>
      (library.cells || []).map((cell) => ({ lib: library.name, ...cell })));
    const total = first.totalCells ?? cells.length;
    while (first.snapshotId && cells.length < Math.min(1000, total)) {
      const page = await scan({ snapshotId: first.snapshotId, offset: cells.length });
      if (!current()) return null;
      if (!page.cells?.length || (page.snapshotId && page.snapshotId !== first.snapshotId))
        throw Error('扫描快照已失效，请重新读取。');
      cells.push(...page.cells);
    }
    return { ...first, cells, partial: Boolean(first.partial || cells.length < total) };
  }
  function bindReferenceEntry(form, entry, read) {
    const fields = form.elements, status = $('registryInventory');
    fields.pdkCode.setAttribute('list', 'registryPdkCodes');
    fields.lib.setAttribute('list', 'registryLibraryNames');
    fields.topCell.setAttribute('list', 'registryCellNames');
    let snapshot = entry;
    const matches = () => snapshot.workspacePath === fields.workspacePath.value.trim() &&
      snapshot.lib === fields.lib.value.trim();
    function showInventory() {
      const cells = matches() ? snapshot.cells || [] : [];
      $('registryCellNames').innerHTML = cells.map((cell) => option(cell.name, cell.name)).join('');
      status.innerHTML = cells.length ? `<details class="pmic-registry-entry">
        <summary>${cells.length} 个单元 · 含 ${cells.filter((c) => c.isTestbench).length} 个测试台</summary>
        <ul>${cells.map((cell) => `<li>${h(cell.name)} · ${h((cell.views || []).join(' / '))}</li>`).join('')}</ul>
      </details>` : '<small class="muted">暂无单元清单，可只读扫描后登记。</small>';
    }
    fields.workspacePath.oninput = () => {
      $('registryLibraryNames').replaceChildren();
      showInventory();
    };
    fields.lib.oninput = showInventory;
    showInventory();
    $('registryRescan').onclick = () => {
      const workspacePath = fields.workspacePath.value.trim(), lib = fields.lib.value.trim();
      if (!workspacePath) return tell('请先填写 Cadence 工程目录。');
      read(status, '正在只读扫描库与单元…', async (current) => {
        const scan = await registryScan(workspacePath, lib, current);
        if (!scan) return;
        const libraries = (scan.libraries || []).map((item) => item.name);
        $('registryLibraryNames').innerHTML = libraries.map((name) => option(name, name)).join('');
        const selected = lib || (libraries.length === 1 ? libraries[0] : '');
        if (!selected) throw Error(libraries.length ? '请选择库名后重新扫描。' : scan.summary || '未找到可用的设计库。');
        const cells = scan.cells.filter((c) => !c.lib || c.lib === selected)
          .map(({ name, views, isTestbench }) => ({ name, views: views || [], isTestbench: Boolean(isTestbench) }));
        if (!cells.length) throw Error('未找到该库的单元，请核对库名和目录。');
        if (scan.totalCells > scan.cells.length) throw Error('单元清单不完整，请缩小扫描范围。');
        fields.lib.value = selected;
        if (!fields.name.value.trim()) fields.name.value = selected;
        snapshot = { workspacePath, lib: selected, cells, cdsLibPath: scan.cdsLibPath || '',
          environmentIdentity: scan.environmentIdentity, acceptedFingerprint: scan.libraryFingerprint,
          scannedAt: new Date().toISOString() };
        form.dataset.unsaved = '1';
        showInventory();
        if (scan.partial) status.insertAdjacentHTML('afterbegin', note(scan.summary || '扫描仅有部分结果，请核对后保存。', true));
      });
    };
    return (fd) => {
      if (entry.id && !matches()) throw Error('库名或目录已变更，请重新扫描后保存。');
      if (snapshot !== entry && state.cadenceEnv?.environmentIdentity &&
          state.cadenceEnv.environmentIdentity !== snapshot.environmentIdentity)
        throw Error('Cadence 环境已变更，请重新扫描后保存。');
      return { ...(matches() ? snapshot : {}), name: fd.get('name').trim(), pdkCode: fd.get('pdkCode').trim(),
        workspacePath: fd.get('workspacePath').trim(), lib: fd.get('lib').trim(),
        topCell: fd.get('topCell').trim(), summary: fd.get('summary').trim() };
    };
  }
  function openExternalLibraryModal({ preferTarget = '', targetLibrary = '', initialPath = '', autoAi = false } = {}) {
    if (!pmic || ingestingOrCreating() || ($('panel').open && !discardPanel())) return;
    rememberTask();
    let preview, lastImport;
    const form = modal('📁 导入外部知识库 / Skill 技能库', `
      <div class="skill-intro" id="extLibSources">
        <div class="buttonbar">
          <label for="extLibFolderPicker" class="doc-upload-btn" tabindex="0">📁 选择本机文件夹</label>
          <label for="extLibFilesPicker" class="doc-upload-btn" tabindex="0">📄 选择一个或多个文件</label>
        </div>
        <input id="extLibFolderPicker" type="file" webkitdirectory directory multiple hidden>
        <input id="extLibFilesPicker" type="file" accept="${docTypes}" multiple hidden>
        <div class="extlib-path-row"><input type="text" name="folderPath" maxlength="520" aria-label="本机文件夹或单文件路径"
          placeholder="或直接粘贴本机文件夹 / 单文件路径，如 D:/PMIC_Docs 或 D:/SOP/buck_check.md">
          <button type="button" class="secondary" data-do="scanExternalFolderPath">本机识别</button></div>
        <small class="muted">先在本机扫描，勾选后再导入。含参考文件的技能包请选择文件夹。支持 MD、TXT、JSON、CSV、XLSX、PDF、DOCX，单个文件 ≤ 2 MiB，最多 120 个文件、共 24 MiB。</small>
        <div class="cols">${pdkTagSelector('导入知识卡的工艺标签')}
          ${check('offlineOnly', '仅本机离线归纳（不调云端模型）')}</div>
      </div>
      <div class="stack" id="extLibResults"></div>
      <small id="extLibSelection" role="status"></small>`,
    '一键导入所选内容', async (fd) => {
      if (!preview || results.inert) throw Error('请先完成文件夹或文件识别。');
      const skills = fd.getAll('skill').map((i) => preview.skills[i]);
      const pdkTag = fd.get('pdkTag');
      const cards = fd.getAll('card').map((i) => {
        const c = preview.cards[i];
        // Keep source tags, including other PDK restrictions, without mutating the inspected items.
        return pdkTag ? { ...c, tags: [...new Set([pdkTag, ...(c.tags || [])])] } : c;
      });
      if (!skills.length && !cards.length) throw Error('请至少勾选一项。');
      const targetLibrary = cards.length ? fd.get('targetLibrary') : 'personal';
      if (targetLibrary !== 'personal' && (!project() || projectReadOnly())) throw Error(readOnlyHint);
      const current = guardUI();
      const payload = { action: 'importExternalLibrary', ...externalPdkOptions(),
        projectId: project() || '', targetLibrary, enableSkills: fd.has('enableSkills'), skills, cards };
      const signature = JSON.stringify(payload);
      const requestId = lastImport?.signature === signature ? lastImport.requestId : uid();
      // Count the extra field's UTF-8 bytes without serializing the entire selection again.
      if (new Blob([signature, ',"requestId":', JSON.stringify(requestId)]).size > 12 * 1024 * 1024)
        throw Error('所选内容超过本机单次请求上限，请分批勾选导入。');
      lastImport = { signature, requestId };
      const result = await post({ ...payload, requestId });
      if (!current()) return;
      const synced = await refresh(project(), true, true);
      if (!current()) return;
      const message = `已导入 ${result.importedSkillCount} 项技能、${result.importedCardCount} 条待核知识卡` +
        (synced ? '' : '，请刷新核对');
      close();
      if (preferTarget === 'skills' && !cards.length) openSkillLibrary(message);
      toast(message);
    }, true);
    const path = form.elements.folderPath, sources = $('extLibSources');
    const results = $('extLibResults'), submit = $('confirmAction'), selection = $('extLibSelection');
    const { pdkTag, offlineOnly } = form.elements;
    function externalPdkOptions() {
      const local = pdkTag?.selectedOptions[0]?.dataset.localOnly === '1';
      return {
        ...(pdkTag?.value ? { pdkCode: pdkTag.value.slice(4) } : {}),
        ...(local || offlineOnly?.checked ? { offlineOnly: true } : {}),
      };
    }
    if (pdkTag) {
      populatePdkTags(pdkTag);
      pdkTag.onchange = () => {
        offlineOnly.disabled = pdkTag.selectedOptions[0]?.dataset.localOnly === '1';
        if (offlineOnly.disabled) offlineOnly.checked = true;
      };
    }
    function resetPreview() {
      preview = null;
      submit.disabled = true;
      results.replaceChildren();
      selection.textContent = $('panelError').textContent = '';
    }
    function syncSelection(changed) {
      const count = (master, name) => {
        if (!master) return 0;
        const items = results.querySelectorAll(`[name="${name}"]`);
        if (changed === master) for (const item of items) item.checked = master.checked;
        const n = [...items].filter((el) => el.checked).length;
        master.indeterminate = n > 0 && n < items.length;
        master.checked = n === items.length;
        return n;
      };
      const skills = count(form.elements.allSkills, 'skill'), cards = count(form.elements.allCards, 'card');
      const over = skills > 120 || cards > 120;
      submit.disabled = over || !(skills || cards);
      selection.textContent = `已选 ${skills} 项技能、${cards} 条知识草稿${over ? ' · 每次最多导入 120 项技能和 120 条知识草稿' : ''}`;
    }
    async function inspectFolder(files) {
      if (sources.inert || form.dataset.busy || !boundToProject(form)) return;
      resetPreview();
      const folderPath = path.value.trim();
      if (!files && !folderPath) return tell('请填写本机文件夹或单文件路径。');
      const current = guardUI(), found = { skills: [], cards: [], skipped: [], sourceDocs: [], aiReady: false, aiRouteLabel: '' };
      sources.inert = true;
      selection.textContent = '正在本机识别文档与技能包…';
      try {
        const batches = files ? externalFileBatches(files, found.skipped) : [null];
        for (const batch of batches) {
          const entries = [];
          if (batch) {
            for (const { file, relativePath } of batch) {
              if (!current()) return;
              entries.push({ relativePath, contentBase64: await readFileBase64(file) });
            }
          }
          if (!current()) return;
          const data = await post({ action: 'inspectExternalLibrary', projectId: project() || '',
            ...(batch ? { entries } : { folderPath }) });
          if (!current()) return;
          appendExternalInspection(found, data);
        }
        results.innerHTML = externalLibraryResults(found, targetLibrary || preferTarget);
        preview = found;
        syncSelection();
        if (autoAi) results.querySelector('[data-do="runAiExternalSynthesize"]')?.focus();
      } catch (e) {
        if (current()) {
          selection.textContent = '';
          tell(e.message || '本机识别失败，请检查文件后重试。');
        }
      } finally {
        sources.inert = false;
      }
    }
    resetPreview();
    form.inspectFolder = inspectFolder;
    form.runAiExternalSynthesize = async () => {
      if (!preview?.sourceDocs.length || sources.inert || form.dataset.busy || !boundToProject(form)) return;
      const current = guardUI(), found = preview;
      const target = form.elements.targetLibrary?.value || targetLibrary || preferTarget;
      // Native entries survive the merge by identity. Generated entries are new objects on every pass.
      const choiceKey = (data, el) => {
        const item = data[el.name + 's'][el.value];
        if (!item.aiGenerated) return item;
        return el.name === 'skill' ? 'skill:' + externalSkillSlug(item) : 'card:' + item.kind + ':' + item.title;
      };
      const unchecked = new Set([...results.querySelectorAll('.extlib-item input:not(:checked)')]
        .map((el) => choiceKey(found, el)));
      const wasDisabled = form.elements.enableSkills?.checked === false;
      sources.inert = results.inert = submit.disabled = true;
      $('panelError').textContent = '';
      selection.textContent = '正在归纳操作流程、设计约束与经验…';
      try {
        const result = await post({ action: 'synthesizeExternalLibrary', projectId: project() || '',
          sourceDocs: found.sourceDocs, existingSkillNames: found.skills.filter((s) => !s.aiGenerated).map((s) => s.name),
          ...externalPdkOptions(), confirmed: true });
        if (!current() || preview !== found) return;
        const merged = mergeExternalSynthesis(found, result);
        results.innerHTML = externalLibraryResults(merged, target);
        preview = merged;
        for (const el of results.querySelectorAll('.extlib-item input')) {
          if (unchecked.has(choiceKey(merged, el))) el.checked = false;
        }
        if (wasDisabled && form.elements.enableSkills) form.elements.enableSkills.checked = false;
      } finally {
        sources.inert = results.inert = false;
        if (current()) syncSelection();
      }
    };
    for (const picker of [$('extLibFolderPicker'), $('extLibFilesPicker')]) {
      picker.onchange = () => {
        const files = [...picker.files];
        picker.value = '';
        if (!files.length) return;
        path.value = '';
        return inspectFolder(files);
      };
    }
    path.oninput = resetPreview;
    path.onkeydown = (event) => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      inspectFolder();
    };
    results.onchange = (event) => syncSelection(event.target);
    if (initialPath) {
      path.value = initialPath;
      void inspectFolder();
    }
    return form;
  }
  const isPdkTag = (t) => typeof t === 'string' && /^pdk:/i.test(t) && t.length > 4;
  function pdkTagKey(t) {
    const code = t.slice(4).trim().toUpperCase();
    return 'PDK:' + (['COMMON', '工艺无关'].includes(code) ? '通用' : code);
  }
  function localPdkTags(targetPdk = state.projectProfile?.targetPdk) {
    return new Set([...registryEntries('pdk'), targetPdk]
      .filter((p) => p?.visibility === 'local_only' && p.code).map((p) => pdkTagKey('PDK:' + p.code)));
  }
  const otherTags = (tags, selected) => selected ? tags.filter((t) => t !== selected) : tags;
  function pdkTagSelector(label = '适用工艺') {
    return `<label class="form-group"><span>${h(label)}</span><select name="pdkTag">
      ${option('', '未标工艺', '')}${option('PDK:通用', 'PDK:通用')}</select></label>`;
  }
  function populatePdkTags(select, selected = '', projectTag = '') {
    const localTags = localPdkTags();
    const tags = activePdkProfiles().filter((p) => p.code).map((p) => 'PDK:' + p.code);
    // Preserve the visibility of bound and historical PDKs even after archival.
    for (const value of new Set([...tags, selected, projectTag])) {
      if (!value || value === 'PDK:通用') continue;
      const local = localTags.has(pdkTagKey(value));
      const opt = new Option(value + (local ? ' · 仅本机' : ''), value);
      if (local) opt.dataset.localOnly = '1';
      select.add(opt);
    }
    select.value = selected;
  }
  function previewPdkBadge(c) {
    const target = state.projectProfile?.targetPdk?.code;
    const source = card(c.id);
    const tags = (c.tags?.length ? c.tags : source?.tags || []).filter(isPdkTag).map(pdkTagKey);
    if (tags.includes('PDK:通用') || (target && tags.includes(pdkTagKey('PDK:' + target)))) return '';
    return c.crossPdk || source?.crossPdk || (target && tags.length)
      ? tag('⚠ 跨工艺参考', 'warn') : '';
  }
  function coreRouteGroups(initialSnapshot) {
    const groups = [
      ['centers', '按中心配置', [...new Set([...state.roles.map((r) => r.center), '验证中心', '产品中心', '管理中心', 'AI中心'])]],
      ['departments', '按部门配置', [...new Set(state.roles.map((r) => r.department))]],
      ['workers', '展开单个员工岗位', state.roles.map((r) => r.id)],
    ];
    return groups.map(([level, title, keys]) => `<details class="route-group" data-group="${level}" ${level === 'centers' ? 'open' : ''}>
      <summary>${h(title)} · ${keys.length}</summary>${keys.map((k) => routeRow(level, k,
        level === 'workers' ? role(k).name + ' · ' + role(k).role : k, initialSnapshot[level][k] || {})).join('')}</details>`).join('');
  }
  function pmicGeminiTag(key) {
    return key.configured ? tag('Gemini API 已配置', 'ok') : tag('Gemini API 未配置', 'muted');
  }
  function syncPmicKeyNotice(form, usesGemini) {
    const configured = state.providers.gemini.configured;
    form.querySelector('#keyStatus').classList.toggle('is-configured', configured);
    const notice = form.querySelector('#keyNotice');
    const reminder = notice.querySelector('strong');
    if (usesGemini && !configured) {
      if (!reminder) notice.insertAdjacentHTML('afterbegin',
        '<strong class="amber">有岗位正在使用 Gemini，请先加密保存 Gemini API Key 再派工。 </strong>');
    } else reminder?.remove();
  }
  function legacyKnowledgeXhigh(snapshot, worker) {
    return worker.id === 'knowledge' && !snapshot.workers.knowledge?.effort &&
      (snapshot.departments[worker.department]?.effort || snapshot.centers['知识中心']?.effort) === 'xhigh';
  }
  function pmicWorkerRoute(snapshot, worker) {
    // Fold only overrides. Inherited fields must keep following the global row after migration.
    const center = worker.center === 'AI 中心' ? 'AI中心' : worker.center;
    const values = {};
    for (const layer of [snapshot.centers[center], snapshot.departments[worker.department], snapshot.workers[worker.id]]) {
      if (!layer) continue;
      if (layer.provider && layer.provider !== (values.provider || snapshot.global.provider)) {
        // model_router._override resets the model even when a later layer switches back to the global channel.
        delete values.model;
        const first = state.modelPresets[layer.provider][0];
        if (layer.provider === snapshot.global.provider && first !== snapshot.global.model) values.model = first;
      }
      Object.assign(values, layer);
    }
    // Small-card extraction has a shorter time budget. Respect an explicit worker choice.
    if (legacyKnowledgeXhigh(snapshot, worker)) values.effort = 'high';
    return values;
  }
  function pmicRouteGroups(snapshot) {
    const groups = [
      ['pmic-arch', '架构规划与前期预研', [
        ['architect', '明澈 · 系统架构', '全芯片架构拓扑、模块预算及「芯助」工程问答基线'],
        ['research', '鹤归 · 规格与资料调研', '厘清规格事实、待确认假设与边界反例'],
        ['feasibility', '墨芯 · 拓扑与可行性预研', '候选路线定量对比、损耗估算与最小验证'],
      ]],
      ['pmic-circuit', '电路设计与参数预算', [
        ['design', '昭明 · 电路实现', '子模块电路拓扑、器件参数推导与待验工况'],
        ['rd_budget', '衡岳 · 误差与功耗预算', '数量级、单位、精度/效率预算与补测判据'],
        ['rd_interface', '端宁 · 跨模块接口核查', '模块引脚信号、时序电平与上下游版本依赖'],
      ]],
      ['pmic-layout', '版图实现与寄生评估', [
        ['layout', '扶摇 · 版图物理实现', '功率大电流回路、对称匹配、面积与可制造性'],
        ['rd_floorplan', '疏影 · 布局与隔离规划', '模块摆位、开关噪声/热隔离与功率地回流路径'],
        ['rd_interconnect', '循迹 · 关键互连与寄生审查', 'SW/敏感走线寄生、过孔电流密度与可靠性检查'],
      ]],
      ['pmic-verify', '独立复核与经验沉淀', [
        ['tech_challenge', '砚衡 · 独立复核与验算', '挑战设计假设、核验 aw-calc 公式与硬边界冲突'],
        ['knowledge', '逐光 · 模块经验提炼', '汇总可接续结论并提炼待核模块经验草稿卡'],
      ]],
    ];
    const byId = new Map(state.roles.map((r) => [r.id, r]));
    const render = (r, title, brief) => routeRow('workers', r.id, title, pmicWorkerRoute(snapshot, r), brief);
    return groups.map(([id, title, members]) => {
      const rows = [];
      for (const [key, name, brief] of members) {
        const r = byId.get(key);
        if (r) rows.push(render(r, name, brief));
      }
      return `<details class="route-group pmic-route-group" data-group="${id}">
        <summary><span>${title} <small>${rows.length} 岗</small></span>
          <span class="route-group-dist"></span><span class="route-group-badge" data-group-badge></span></summary>
        ${rows.join('')}</details>`;
    }).join('');
  }
  // Only routing fields participate in preset comparison and undo. Never capture the key input.
  function pmicRouteValues(form) {
    const routes = { workers: {} };
    for (const row of form.querySelectorAll('.route-row')) {
      const values = {};
      for (const select of row.querySelectorAll('select')) {
        if (select.value) values[select.dataset.setting] = select.value;
      }
      if (values.model === 'custom') values.custom = row.querySelector('[data-setting=custom]').value;
      if (row.dataset.level === 'global') routes.global = values;
      else if (Object.keys(values).length) routes.workers[row.dataset.route] = values;
    }
    return routes;
  }
  function syncPmicGroups(form, expandOverrides = false) {
    const routes = pmicRouteValues(form), globalProvider = routes.global.provider;
    let usesGemini = false;
    for (const group of form.querySelectorAll('.pmic-route-group')) {
      const distribution = { codex: 0, gemini: 0 };
      for (const row of group.querySelectorAll('[data-level=workers]')) {
        const effectiveProvider = routes.workers[row.dataset.route]?.provider || globalProvider;
        distribution[effectiveProvider]++;
        row.querySelector('[data-setting=tier]').disabled = effectiveProvider === 'gemini';
        const inherit = row.querySelector('[data-setting=model] option[value=""]');
        inherit.textContent = effectiveProvider !== globalProvider ? '通道默认' : '继承全局';
      }
      usesGemini ||= distribution.gemini > 0;
      group.querySelector('.route-group-dist').textContent = [
        distribution.codex && `Codex × ${distribution.codex}`,
        distribution.gemini && `Gemini × ${distribution.gemini}`,
      ].filter(Boolean).join(' · ');
      const count = group.querySelectorAll('.route-row.is-set').length;
      const badge = group.querySelector('[data-group-badge]');
      badge.textContent = count ? `已自定义 ${count} 岗` : '全部继承全局';
      badge.classList.toggle('active', count > 0);
      if (expandOverrides) group.open = count > 0;
    }
    syncPmicKeyNotice(form, usesGemini);
    for (const button of form.querySelectorAll('[data-pmic-preset]')) {
      const preset = pmicRoutePresets[button.dataset.pmicPreset];
      const active = sameRouting(routes.workers, preset.workers) && (!preset.global || sameRouting(routes.global, preset.global));
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    }
  }
  const pmicRoutePresets = {
    all_global: { label: '全程统一继承全局', workers: {} },
    strict_review: {
      label: '敏捷研发 + 架构/复核高阶把关（推荐）',
      global: { provider: 'codex', model: 'gpt-6.3-astra', effort: 'medium', tier: 'priority' },
      workers: { architect: { effort: 'high' }, tech_challenge: { effort: 'high' } },
    },
    cross_review: {
      label: 'Codex 设计 + Gemini 异构复核',
      global: { provider: 'codex', model: 'gpt-6.3-astra', effort: 'medium', tier: 'priority' },
      workers: { tech_challenge: { provider: 'gemini', model: 'gemini-4-carbon', effort: 'high' } },
    },
  };
  function setPmicRoutes(form, preset) {
    for (const row of form.querySelectorAll('.route-row')) {
      const { level, route } = row.dataset;
      const values = level === 'global' ? preset.global : preset.workers[route] || {};
      if (values) {
        row.querySelector('[data-setting=provider]').value = values.provider || '';
        syncRoute(row, 'provider'); // Rebuild model choices and clear any custom identifier.
        for (const select of row.querySelectorAll('select')) select.value = values[select.dataset.setting] || '';
        if (values.model === 'custom') row.querySelector('[data-setting=custom]').value = values.custom;
      }
      syncRoute(row);
    }
    syncPmicGroups(form, true);
  }
  function clearPmicPresetUndo(form) {
    delete form.routeUndo;
    form.querySelector('.pmic-preset-undo').hidden = true;
  }
  function applyPmicPreset(form, id) {
    const preset = pmicRoutePresets[id], previous = pmicRouteValues(form);
    const changedWorkers = Object.keys({ ...previous.workers, ...preset.workers }).filter((key) =>
      !sameRouting(previous.workers[key], preset.workers[key])).length;
    const changedGlobal = preset.global && !sameRouting(previous.global, preset.global);
    if (changedWorkers || changedGlobal) {
      form.routeUndo = {
        previous, dirty: form.dataset.routeDirty,
        expanded: [...form.querySelectorAll('.pmic-route-group[open]')].map((group) => group.dataset.group),
      };
      const hint = form.querySelector('.pmic-preset-undo');
      const scope = [changedGlobal && '全局', changedWorkers && `${changedWorkers} 岗`].filter(Boolean).join('及');
      hint.querySelector('span').textContent = `已套用预设（覆盖${scope}原配置）`;
      hint.hidden = false;
    } else clearPmicPresetUndo(form);
    setPmicRoutes(form, preset);
    form.dataset.routeDirty = form.dataset.unsaved = '1';
  }
  function undoPmicPreset(form) {
    if (!form.routeUndo) return;
    const { previous, dirty, expanded } = form.routeUndo;
    setPmicRoutes(form, previous);
    for (const group of form.querySelectorAll('.pmic-route-group')) group.open = expanded.includes(group.dataset.group);
    if (!dirty) {
      delete form.dataset.routeDirty;
      if (!$('providerKey').value) delete form.dataset.unsaved;
    }
    clearPmicPresetUndo(form);
  }
  function modelRouting() {
    const appearance = `<label class="theme-setting"><span><b>外观主题</b>${pmic ? tag('即时生效', 'ok') : ''}<small>仅在本机保存，选择后立即生效</small></span>
      <select name="theme" aria-label="外观主题">${Object.entries(themes)
        .map(([value, label]) => option(value, label, theme)).join('')}</select></label>` +
      team.keyringWarning() + (pmic ? assistant.environmentCard() : '');
    const bindTheme = (form) => {
      form.elements.theme.onchange = (event) => {
        theme = event.target.value;
        try { localStorage.setItem('aw.theme', theme); } catch { tell('主题已切换，浏览器未允许保存偏好。'); }
        applyTheme();
      };
    };
    if (!state.modelRouting || offline)
      return bindTheme(modal('设置', appearance + note('连接本机工作台后可设置模型路由。')));
    const initialSnapshot = structuredClone(state.modelRouting);
    const key = state.providers.gemini;
    const codex = tag(state.providers.codex.available ? 'Codex CLI 可用' : '未找到 Codex CLI',
      state.providers.codex.available ? 'ok' : 'warn');
    const legacy = pmic && [initialSnapshot.centers, initialSnapshot.departments]
      .some((level) => Object.values(level).some((entry) => Object.keys(entry).length));
    const settings = pmic ? `<div class="pmic-route-settings">${appearance}
      <section class="panel route-skills"><h3>模型技能 ${tag('即时生效', 'ok')}</h3>
        ${skillLibraryButton('🧩 全局模型技能库（' + (state.skills?.length || 0) + '）')}
        <small>技能单独保存，立即生效</small></section></div>
      <div class="route-intro pmic-route-status">${codex}<span data-gemini-status>${pmicGeminiTag(key)}</span>
        <span>芯助顾问：${h(pmicModelText(state.assistantModel || state.model || '未就绪'))}</span>
        <span>规格书提炼：${h(pmicModelText(state.ingestReady && state.ingestModel ? state.ingestModel : '本机规则模板'))}</span>
        <small>模型配置点击底部保存生效。单岗指定优先于全局默认，适用于下一次预览与派工，在途作业不变。</small>
      </div>` : appearance + `<div class="route-intro">${codex}<span>岗位优先，其次是部门、中心，最后使用全局默认。保存后对下一次预览生效，已派工作不变。</span></div>`;
    const body = `${settings}
      ${state.warning ? note(state.warning, true) : ''}
      <section class="vault"><div class="row"><h3>Gemini API Key</h3>${pmic ? tag('单独保存', 'info') : ''}<span id="keyStatus">${h(keyStatus(key))}</span></div>
        <div class="vault-controls"><input type="password" id="providerKey" maxlength="512" autocomplete="off"
        autocapitalize="off" spellcheck="false" aria-label="Gemini API Key" placeholder="仅写入本机密钥库，保存后不回显">
        ${btn('saveProviderKey', '加密保存密钥', '', 'secondary')}
        ${btn('clearProviderKey', '清除密钥', '', 'ghost', 'id="clearProviderKey" ' + (canClearKey(key) ? '' : 'disabled'))}</div>
        <small id="keyNotice" role="status">密钥单独保存。Gemini 将收到该岗位的工作包和获准查阅的资料，使用前请确认外发范围。</small>
      </section>
      ${legacy ? note('检测到旧版中心/部门级路由覆盖，已自动折算至对应芯片研发岗位；保存后将清理旧版中心/部门层级。', true) : ''}
      ${pmic ? `<h3>模型路由 ${tag('底部保存生效', 'info')}</h3>` : ''}${routeRow('global', '', '全局默认', initialSnapshot.global)}
      <p class="notice-text">Gemini Helium 与 3.5 Flash Lite 的极高强度会按${pmic ? '「高」档' : ' high '}执行。实际参数以派工预览为准。</p>
      ${pmic ? `<div class="pmic-route-presets"><b>一键快捷配置</b>
        ${Object.entries(pmicRoutePresets).map(([id, preset]) =>
          btn('pmicPreset', preset.label, id, '', `data-pmic-preset="${id}"`)).join('')}
      </div><div class="pmic-preset-undo" hidden><span role="status"></span>
        ${btn('undoPmicPreset', '撤销本次预设', '', 'plain mini')}</div>${pmicRouteGroups(initialSnapshot)}` : coreRouteGroups(initialSnapshot)}`;
    const saveRouting = async () => {
      if ($('providerKey').value) throw Error('请先单独加密保存或清空密钥输入框。');
      if (!sameRouting(initialSnapshot, state.modelRouting))
        throw Error('模型路由已在其他窗口修改，请关闭后重新打开并核对最新设置。');
      const routing = structuredClone(initialSnapshot);
      if (pmic) {
        routing.centers = {};
        routing.departments = {};
      }
      for (const row of form.querySelectorAll('.route-row')) {
        const values = {};
        for (const select of row.querySelectorAll('select')) {
          if ((!pmic && select.disabled) || !select.value) continue;
          const setting = select.dataset.setting;
          if (setting === 'model' && select.value === 'custom') {
            const input = row.querySelector('[data-setting=custom]');
            values.model = input.value.trim();
            if (!values.model) {
              const group = row.closest('details');
              if (group) group.open = true;
              requestAnimationFrame(() => input.focus());
              throw Error('请填写 ' + row.querySelector('.route-name b').textContent + ' 的自定义模型标识。');
            }
          } else values[setting] = select.value;
        }
        const { level, route } = row.dataset;
        if (level === 'global') routing.global = { tier: 'default', ...values };
        else if (Object.keys(values).length) routing[level][route] = values;
        else delete routing[level][route];
      }
      const request = { action: 'saveModelRouting', routing, expectedRouting: initialSnapshot };
      if (pmic && legacyKnowledgeXhigh(initialSnapshot, role('knowledge')) && routing.workers.knowledge?.effort === 'xhigh')
        request.knowledgeEffortExplicit = true;
      await post(request);
      close();
      await refresh(project(), true);
      toast('已保存路由。下一次预览将按新设置分配模型。');
    };
    const form = pmic
      ? modal('设置 · 主题、环境与模型配置', body, '保存模型配置', saveRouting, true)
      : modal('设置 · 模型与部门路由', body, '保存模型路由', saveRouting, true);
    bindTheme(form);
    if (pmic) {
      form.classList.add('pmic-routing');
      form.querySelector('.pmic-route-settings .pa-dialog')?.insertAdjacentHTML('beforeend',
        '<small>环境单独保存，立即生效</small>');
    }
    for (const row of form.querySelectorAll('.route-row')) {
      const custom = row.querySelector('[data-setting=custom]');
      if (!custom.hidden) row.querySelector('[data-setting=model]').value = 'custom';
      syncRoute(row);
    }
    if (pmic) syncPmicGroups(form, true);
    form.addEventListener('input', (e) => {
      if (e.target.matches('[data-setting]')) {
        form.dataset.routeDirty = '1';
        if (pmic) clearPmicPresetUndo(form);
      }
    });
    form.onchange = (e) => {
      const row = e.target.closest('.route-row');
      if (row) {
        syncRoute(row, e.target.dataset.setting);
        if (pmic) syncPmicGroups(form);
      }
    };
    $('providerKey').onkeydown = (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        form.querySelector('[data-do=saveProviderKey]').click();
      }
    };
  }
  function sprite(id, working = false) {
    const color =
      role(id).center === '技术中心' ? 'var(--cyan)' : role(id).center === '知识中心' ? 'var(--violet)' : 'var(--mint)';
    const palette = {
      A: 'var(--desk-ink)',
      D: 'var(--desk-screen)',
      B: 'var(--desk-seat)',
      H: 'var(--desk-hair)',
      Y: 'var(--desk-face)',
      R: 'var(--desk-neck)',
      E: 'var(--desk-ink)',
      I: color,
      G: working ? 'var(--desk-live)' : 'var(--desk-idle)',
      T: 'var(--desk-top)',
      S: 'var(--desk-leg)',
      W: 'var(--desk-paper)',
    };
    const map = [
      '      HHHHH              ',
      '     HHHHHHH             ',
      '     HHYYYYYH  AAAAAAAA  ',
      '     HYYYEYY   ADDDDDDA  ',
      '     YYYYYYY   ADGGGDDA  ',
      '      YYYYY    ADGDDDDA  ',
      '       RY      ADGGGGDA  ',
      '     IIIIII    ADDDDDDA  ',
      '    I IIIII    AAABBAAA  ',
      '    IIIIIII       BB     ',
      '    BIIYYYYY   BBBBBB    ',
      '   BBBBIIIIII  WWWWWWW   ',
      ' TTSTTTTTTTTTTTTTTTTTTTT ',
      ' SSSSSSSSSSSSSSSSSSSSSSS ',
      '  SS  BB  DD        SS   ',
      '  SS  BB  DD        SS   ',
      '  SS BBB  DDD       SS   ',
      ' AAAAABBAADDDAAAAAAAAAA  ',
    ];
    let paths = {};
    map.forEach((row, y) =>
      [...row].forEach((v, x) => {
        if (palette[v]) paths[v] = (paths[v] || '') + 'M' + x + ' ' + y + 'h1v1h-1z';
      }),
    );
    return (
      '<svg class="pixelDesk" viewBox="0 0 25 19" shape-rendering="crispEdges" aria-hidden="true">' +
      Object.entries(paths)
        .map(([v, d]) => `<path d="${d}" fill="${palette[v]}"/>`)
        .join('') +
      '</svg>'
    );
  }
  function workerLink(t) {
    if (!t.id) return '';
    return (
      'data-do="worker" tabindex="0" role="button" aria-label="查看 ' +
      h(role(t.worker).name) +
      ' 的工作 ' +
      h(t.id) +
      '" data-key="' +
      h(t.id) +
      '"'
    );
  }
  async function focusWorker(key) {
    const r = state.runs.find((item) => item.steps.some((t) => t.id === key));
    if (!r) throw Error('暂时找不到此岗位的工作记录，请刷新。');
    setMenu(false);
    const form = pmic && $('flowReader')?.dataset.runid === r.id ? $('flowReader') :
      $('panel').open && $('panelForm')?.dataset.runid === r.id ? $('panelForm') : await openRun(r.id);
    if (!form) return;
    for (const row of form.querySelectorAll(pmic ? '.task-block[data-step]' : '[data-step]')) {
      row.open = row.dataset.step === key;
      if (row.open) {
        row.querySelector('summary').focus({ preventScroll: true });
        row.scrollIntoView({ block: 'center' });
      }
    }
  }
  function pmicPipeModel(t, w, standby) {
    if (!standby) return pmicModelText(t.resolvedModel ? modelLabel(t.resolvedModel, true) : t.engine);
    if (!state.enabled) return '模型未启用';
    const routing = state.modelRouting;
    if (!routing || !w.id) return '';
    const overrides = pmicWorkerRoute(routing, w);
    const route = { ...routing.global, ...overrides };
    // A provider-only switch resets the inherited model, just as in model_router._override.
    if (route.provider !== routing.global.provider && !overrides.model) route.model = state.modelPresets[route.provider][0];
    return modelLabel(route, true);
  }
  function pmicPipeNode(t, standby, destination) {
    const w = role(t.worker), subtask = t.subtask || t.coreSubtask;
    const on = t.state === 'running' && !standby;
    const stateKey = on ? 'working' : ['done', 'approved'].includes(t.state) ? 'done' :
      t.state === 'asking' ? 'asking' : t.state === 'review' ? 'paused' :
      ['failed', 'blocked', 'stopped'].includes(t.state) ? 'failed' : standby ? 'standby' : (t.state || 'queued');
    const modelInfo = pmicPipeModel(t, w, standby);
    const seat = subtask ? w.role : standby && destination ? destination : w.name;
    return `<div ${workerLink(t)} class="pmic-pipe-node" data-state="${h(stateKey)}" title="${h(t.live || t.goal || w.brief)}">
      <i class="pmic-pipe-dot" data-state="${h(stateKey)}" aria-hidden="true"></i>
      <div class="pmic-pipe-main">
        <div class="pmic-pipe-role"><b>${h(subtask ? short(subtask, 26) : w.role)}</b> <span class="pmic-pipe-seat">${h(seat)}</span></div>
        <div class="pmic-pipe-meta">${modelInfo ? `<span class="pmic-pipe-model">${h(modelInfo)}</span>` : ''}
          <span class="pmic-pipe-state">${h(standby ? '待派工' : labels[t.state] || '未启动')}</span></div>
      </div></div>`;
  }
  function pmicPipeline(groups, standby, options) {
    const deliveryTarget = options.deliveryTarget || '', flow = options.flow || '';
    const sinkState = options.sinkDone ? 'done' : 'standby';
    if (deliveryTarget === 'analysis' && flow !== 'distill' && !groups.some((g) => g.stage === '知识整理'))
      groups.push({ stage: '产出归宿', rows: [] });
    const columns = groups.map(({ stage, rows }, idx) => {
      const destination = stage === '知识整理' ? (deliveryTarget === 'architecture' ? '汇入项目架构' : '提炼待核知识卡') : '';
      const sink = !rows.length;
      const nodes = sink ? `<div class="pmic-pipe-node" data-state="${sinkState}">
        <i class="pmic-pipe-dot" data-state="${sinkState}" aria-hidden="true"></i>
        <div class="pmic-pipe-main"><b>专项分析报告</b><small>直出结论 · 不自动建卡</small></div></div>` :
        rows.map((t) => pmicPipeNode(t, standby, destination)).join('');
      return `<div class="pmic-pipe-stage${sink ? ' is-sink' : ''}">
        <div class="pmic-pipe-head"><span class="pmic-pipe-idx">${idx + 1}</span><span class="pmic-pipe-title">${h(stage)}</span>
          ${rows.length > 1 ? `<span class="pmic-pipe-count">并行 ×${rows.length}</span>` : ''}
          ${destination && !standby ? `<small class="pmic-pipe-destination">${destination}</small>` : ''}</div>
        <div class="pmic-pipe-nodes">${nodes}</div></div>`;
    });
    return `<div class="pmic-pipeline"><div class="pmic-pipeline-track">${columns.join('<span class="pmic-pipe-arrow" aria-hidden="true">→</span>')}</div></div>`;
  }
  function graph(steps, standby = false, options = {}) {
    const groups = [];
    const waves = pmic && workWaves(steps);
    for (const t of steps) {
      if (waves && isRdWork(t)) {
        if (t === waves[0][0]) groups.push({ stage: '第一梯队 · 底座先行', rows: waves[0] },
          { stage: '第二梯队 · 耦合精算', rows: waves[1] });
        continue;
      }
      const c = role(t.worker).center;
      const stage =
        t.worker === 'tech_challenge'
          ? '独立复核'
          : c === '研发中心'
            ? '研发执行'
            : c === '知识中心'
              ? '知识整理'
              : '技术预研';
      if (!groups.length || groups.at(-1).stage !== stage) groups.push({ stage, rows: [] });
      groups.at(-1).rows.push(t);
    }
    if (pmic) return pmicPipeline(groups, standby, options);
    return (
      '<div class="dotField"><div class="stage-graph">' +
      groups
        .map(
          ({ stage, rows }) =>
            '<div class="stage-col"><small>' +
            stage +
            '</small>' +
            rows
              .map((t) => {
                const on = t.state === 'running' && !standby;
                const subtask = pmic && (t.subtask || t.coreSubtask);
                const label = role(t.worker).role + (subtask ? ' · ' + short(subtask, 12) : '');
                return `<div ${workerLink(t)} class="stage ${on ? 'working' : ['done', 'approved'].includes(t.state) ? 'done' : t.state === 'asking' ? 'asking' : t.state === 'review' ? 'paused' : ''}" title="${h(t.live || t.goal || role(t.worker).brief)}">${sprite(t.worker, on)}<b>${h(role(t.worker).name)} · ${h(label)}</b><small>${h(standby ? '待派工' : labels[t.state] || '未启动')}</small></div>`;
              })
              .join('') +
            '</div>',
        )
        .join('<span class="arrow">→</span>') +
      '</div></div>'
    );
  }
  function activeRuns() {
    if (pmic) return state.runs.filter((r) =>
      r.steps.some((s) => ['asking', 'running', 'queued'].includes(s.state)) ||
      (!r.stale && ['asking', 'running', 'queued', 'waiting', 'review'].includes(r.state)));
    return state.runs.filter((r) =>
      ['asking', 'running', 'queued', 'waiting', 'review'].includes(r.state) ||
      r.steps.some((s) => ['asking', 'running', 'queued'].includes(s.state)));
  }
  function currentRun(runs = activeRuns()) {
    return runs.find((r) => r.id === focusRunId) ||
      runs.find((r) => r.steps.some((s) => s.state === 'asking')) || runs[0] || state.runs[0];
  }
  function canEditGoal() {
    const room = state.collab;
    return !room?.enabled || (!projectReadOnly() && (room.isHost || team.domains(room).includes('architecture')));
  }
  function knowledgeStats() {
    const extracted = new Set();
    const counts = { active: 0, potential: 0, draft: 0, stale: 0 };
    for (const c of state.cards) {
      const source = c.sourceJob || (c.sourceKey?.startsWith('job|') && c.sourceKey.split('|')[1]);
      if (source) extracted.add(source);
      if (c.state === 'retired') continue;
      if (c.stale) counts.stale++;
      else if (c.state === 'active' || c.state === 'draft') counts[c.state]++;
    }
    const potential = state.runs.filter((r) => !r.stale && !['failed', 'stopped'].includes(r.state) &&
      !r.steps.some((s) => extracted.has(s.id)));
    counts.potential = potential.length;
    return { counts, potential };
  }
  function renderFunnel() {
    const { counts } = knowledgeStats();
    const max = Math.max(1, ...Object.values(counts));
    const list = $('knowledgeCounts');
    // Keep the buttons themselves stable: an open drawer may still own their return focus.
    if (!list.childElementCount) list.innerHTML = Object.keys(counts).map((key) =>
      `<button data-do="knowledge" data-kp="${key}" aria-controls="knowledgeDrawer">
        <svg viewBox="0 0 200 28" preserveAspectRatio="none" aria-hidden="true">
          <path d="M5 1H195Q200 1 198 6L191 23Q189 27 185 27H15Q11 27 9 23L2 6Q0 1 5 1Z" />
        </svg>${key === 'potential' ? '潜在' : labels[key]}<b class="kp-count"></b></button>`,
    ).join('');
    for (const button of list.children) {
      const count = counts[button.dataset.kp];
      button.querySelector('.kp-count').textContent = count;
      button.style.setProperty('--share', 48 + Math.round(52 * count / max) + '%');
    }
  }
  function renderRoles() {
    const runs = activeRuns(), focus = currentRun(runs);
    $('runCount').textContent = runs.length;
    $('roles').innerHTML = runs.map((r) => {
      const asking = r.steps.some((s) => s.state === 'asking');
      const working = r.steps.some((s) => s.state === 'running');
      const label = asking ? '待拍板' : working ? labels.running : labels[r.state] || r.state;
      const dots = r.steps.map((s) => `<i data-state="${h(s.state)}"></i>`).join('');
      return `<button data-do="focusRun" data-run="${h(r.id)}" data-key="${h(r.id)}"
        class="worker${asking ? ' asking' : ''}${working ? ' working' : ''}" aria-pressed="${focus === r}"
        title="${h(r.task)} · ${h(label)} · ${r.done}/${r.steps.length} 步已交付">
        <span class="work-name">${h(r.task)}</span><span class="step-dots" aria-hidden="true">${dots}</span>
        <small>${h(label)}</small></button>`;
    }).join('') || '<small class="muted">暂无运行中的工作</small>';
  }
  function teamSidebar(room) {
    const box = $('teamSidebar');
    box.hidden = !room?.enabled;
    if (box.hidden) return box.replaceChildren();
    const members = room.members, online = members.filter((m) => m.online);
    const versions = ['architecture', 'circuit', 'layout', 'verification'].map((domain) => {
      const member = members.find((m) => m.domains.includes(domain));
      const current = reviewData.items.filter((d) => (!pmic || d.shared) && d.domain === domain && d.isCurrent && d.state === 'approved')
        .sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt)))[0];
      const who = member ? member.name + (member.memberId === room.memberId ? '（我）' : '') : '空缺';
      return `<div data-domain="${domain}" class="domain-row">
        <span>${team.domainLabel(domain)}</span><span title="${h(who)}">${h(who)}</span>
        <b title="${h(current?.subject || '暂无接收版')}">${current ? 'V' + h(current.major) : '—'}</b>
        <small class="${member?.online ? 'mint' : 'muted'}">${member ? member.online ? '在线' : '离线' : '待认领'}</small></div>`;
    }).join('');
    box.innerHTML = `<button class="side-cap" data-do="nav" data-key="team"
      title="${h(online.map((m) => m.name).join('、'))}"><span>成员在线</span><small>${online.length} / ${members.length}</small></button>
      ${pmic ? '<small class="domain-caption">各域共享接收版</small>' : ''}
      <div class="domain-list" aria-label="${pmic ? '各域共享接收版' : '各域最近接收版'}">${versions}</div>`;
  }
  // Mirror _clean_onchip_topology for archived documents and clients reading old snapshots.
  // The editor must always submit the original topology, so never edit its arrays or items.
  function cleanArchTopology(topology) {
    const list = (value) => Array.isArray(value) ? value : [];
    const text = (value) => typeof value === 'string' ? value.trim() : '';
    const charter = (value) => pmic ? Array.from(text(value).replace(/\s+/g, ' ')).slice(0, 240).join('').trimEnd() : '';
    const phases = new Map([
      ['P1', 'P1'], ['1', 'P1'], ['第一批', 'P1'], ['阶段1', 'P1'],
      ['P2', 'P2'], ['2', 'P2'], ['第二批', 'P2'], ['阶段2', 'P2'],
      ['P3', 'P3'], ['3', 'P3'], ['第三批', 'P3'], ['阶段3', 'P3'],
    ]);
    const blocks = list(topology?.blocks).map((b) => {
      const phase = pmic && phases.get(Number.isInteger(b?.phase) ? String(b.phase) : text(b?.phase).toUpperCase());
      const targets = charter(b?.targets), boundary = charter(b?.interface);
      return {
        id: text(b?.id), name: text(b?.name), group: text(b?.group), summary: text(b?.summary),
        signals: (typeof b?.signals === 'string' ? b.signals.split(/[,，、;；\s/]+/) : list(b?.signals)).map(text).filter(Boolean),
        ...(phase ? { phase } : {}), ...(targets ? { targets } : {}), ...(boundary ? { interface: boundary } : {}),
      };
    }).filter((b) => b.id && b.name);
    const blockIds = new Set(blocks.map((b) => b.id));
    const flows = list(topology?.flows).map((f) => ({
      from: text(f?.from), to: text(f?.to), label: text(f?.label), kind: text(f?.kind),
    })).filter((f) => f.from !== f.to && blockIds.has(f.from) && blockIds.has(f.to));
    const pins = list(topology?.pins).map((p) => ({
      name: text(p?.name), side: text(p?.side), desc: text(p?.desc),
    })).filter((p) => p.name);
    const application = {};
    for (const key of ['vin', 'vout', 'fsw', 'inductor', 'cout', 'feedback']) {
      const value = text(topology?.application?.[key]);
      if (value) application[key] = value;
    }
    const clean = { title: text(topology?.title), blocks, flows, pins, application };
    const noiseName = /^\d+(?:[./~～-]\d+)?$|^[一二三四五六七八九十]+[、.．]|^第[一二三四五六七八九十\d]+[章节部分]|(?:验收表|对照表|一览表|统计表|职责矩阵|保护修订|模式检查|指标与保护)$|(?:→|⇒|->).*表$/;
    function external(block) {
      const id = block.id.toLowerCase(), name = block.name.trim(), desc = name + ' ' + (block.summary || '');
      if (pmic && /^(?:电感\s*)?L\d+(?:\s*电感)?$/i.test(name)) return true;
      if (/外部电感|片外电感|^电感\s*L\b|输出电容|外部输出|片外电容|^COUT\b|外部反馈|外部分压|片外反馈|分压电阻网络|外部上拉|片外上拉|^RPU\b/i.test(name)) return true;
      const internal = /UVLO|LDO|钳位|保护/i;
      if (/输入电源与\s*CIN|外部输入|片外输入|输入去耦|^CIN\b/i.test(name) && !internal.test(name)) return true;
      if ((/系统负载|外部负载|负载与状态接收|^RLOAD\b/i.test(name) || /^(load|rload)$/.test(id) && /负载/.test(name))
          && !/轻载|负载检测|瞬态补偿/.test(name)) return true;
      return /^(input|cin)$/.test(id) && /CIN|输入电源|去耦回路/i.test(desc) && !internal.test(desc)
        || /^(inductor|ext_l)$/.test(id) || /^(output|cout)$/.test(id) && /输出节点|COUT/i.test(name)
        || /^(pullup|pg_pullup)$/.test(id) && /上拉/.test(name);
    }
    const internal = blocks.filter((b) => !external(b));
    const noise = new Set(internal.filter((b) => noiseName.test(b.name.trim())).map((b) => b.id));
    let kept = internal.filter((b) => !noise.has(b.id));
    if (pmic) {
      const real = kept.filter((b) => !/(?:参考模块.*|职责与接口)待核/s.test(b.summary));
      if (real.length) kept = real;
    }
    if (kept.some((b) => b.id.toLowerCase() !== 'feedback' && /反馈|基准|控制|调节核心|误差|采样/.test(b.name)))
      kept = kept.filter((b) => b.id.toLowerCase() !== 'feedback' || !/前馈网络/.test(b.name));
    const ids = new Set(kept.map((b) => b.id));
    const reference = /参考拓扑（待核）$/.test(clean.title) || ['ref', 'fb', 'ctrl', 'pwr', 'prot', 'seq'].every((k) => ids.has(k));
    if (kept.length === blocks.length && !reference) return clean;
    const edges = flows.filter((f) => ids.has(f.from) && ids.has(f.to));
    // Only a spurious heading can be bypassed. External circuitry terminates at pads.
    for (const from of ids) {
      const seen = new Set([from]), queue = flows.filter((f) => f.from === from && noise.has(f.to));
      while (queue.length && edges.length < 96) {
        const { to, kind = 'control' } = queue.shift();
        if (seen.has(to)) continue;
        seen.add(to);
        if (noise.has(to)) queue.push(...flows.filter((f) => f.from === to));
        else if (ids.has(to) && !edges.some((f) => f.from === from && f.to === to))
          edges.push({ from, to, kind, label: '关联（待核）' });
      }
    }
    function linkArchOrphans(blocks, edges) {
      const hub = (id, re) => (blocks.find((b) => b.id.toLowerCase() === id) || blocks.find((b) => re.test(b.name)))?.id;
      const ctrl = hub('ctrl', /控制核心|调节核心|控制环路|控制器|调制|DCS|COT/i), pwr = hub('pwr', /功率|MOSFET|开关管|输出级/i);
      const fb = hub('fb', /反馈|采样|误差|调理/), prot = hub('prot', /保护|仲裁|协调|打嗝/);
      const interfaces = [
        [/PG|电源正常|窗口监测|开漏输出/i, fb, true, '输出采样', 'sense'],
        [/电流检测|电流采样|限流|过流|OCP|ZCD/i, pwr, true, '电流采样', 'sense'],
        [/欠压|UVLO|电源监测|电源及温度|过温|OTP/i, prot, false, '故障', 'protect'],
        [/使能|启停|启动|时序|状态机/, ctrl, false, '使能', 'control'],
        [/模式|PWM|PFM|时钟|振荡/i, ctrl, false, '模式', 'control'],
        [/偏置|基准|带隙|BGR/i, fb, false, '基准', 'analog'],
        [/反馈|误差|补偿|采样/, ctrl, false, '反馈', 'sense'],
        [/保护|仲裁|协调|打嗝/, ctrl, false, '保护', 'protect'],
        [/功率|驱动|MOSFET|开关管|输出级/i, ctrl, true, '驱动', 'control'],
        [/.*/, ctrl, false, '关联', 'control'],
      ];
      const linked = new Set(edges.flatMap((e) => [e.from, e.to])), ids = blocks.map((b) => b.id);
      for (const { id, name } of blocks) {
        if (linked.has(id)) continue;
        const [, preferred, receives, label, kind] = interfaces.find(([re]) => re.test(name));
        const other = [preferred, ctrl, pwr, fb, prot, ...ids.filter((k) => linked.has(k)), ...ids].find((k) => k && k !== id);
        edges.push({ from: receives ? other : id, to: receives ? id : other, label: label + '（待核）', kind });
        linked.add(id).add(other);
      }
    }
    if (ids.size >= 4) linkArchOrphans(kept, edges);
    return { ...clean, blocks: kept, flows: edges };
  }

  // Rank by electrical function, not model output order. Reserve the right edge for the SW and PG interfaces.
  function archRole({ name, group }) {
    if (/同步\s*MOSFET|功率级|开关管|输出级|功率通路/i.test(name)) return 'power';
    if (/\bPG\b|PGOOD|电源正常|窗口监测|开漏输出/i.test(name)) return 'pg';
    if (/电流检测|电流采样|限流|过流|OCP|零电流|ZCD/i.test(name)) return 'sense';
    if (/驱动|死区/.test(name)) return 'driver';
    if (/仲裁|运行协调|保护执行|保护逻辑/.test(name)) return 'arbiter';
    if (/打嗝|恢复/.test(name)) return 'hiccup';
    if (/使能|软启动|启停|启动|上电|时序|状态机/.test(name)) return 'startup';
    if (/欠压|UVLO|电源监测|电源及温度|过温|OTP/i.test(name)) return 'monitor';
    if (/反馈|采样|误差|补偿|调理|VFB/i.test(name)) return 'feedback';
    if (/偏置|带隙|基准|BGR|bandgap/i.test(name)) return 'bias';
    if (/控制核心|调节核心|控制环路|控制器|DCS|COT|调制/i.test(name)) return 'ctrl';
    if (/模式|PWM|PFM|占空比|振荡|时钟|频率/i.test(name)) return 'mode';
    return group === 'power' ? 'powerAux' : group === 'control' ? 'controlAux' : 'aux';
  }

  function archLayout(blocks) {
    const n = blocks.length, cols = n <= 3 ? n || 1 : n > 15 ? 4 : 3;
    const rows = Math.ceil(n / cols) || 1, height = rows === 1 ? 116 : 68, gap = 48;
    const w = Math.min(200, (582 - gap * (cols - 1)) / cols), dx = cols === 2 ? 320 : w + gap, dy = height + 52;
    const dieH = Math.max(306, rows * height + (rows - 1) * 52 + 48);
    const nodes = blocks.map((block, i) => ({ block, role: archRole(block), col: i, row: 0 }));
    if (rows > 1) {
      const left = ['startup', 'bias', 'monitor'];
      const center = ['feedback', 'ctrl', 'mode', 'controlAux', 'arbiter'];
      const right = ['power', 'driver', 'sense', 'powerAux', 'pg'];
      const zones = [left, center, right];
      if (cols === 4) zones.splice(1, 0, ['aux', 'hiccup']);
      else {
        left.push('aux');
        center.push('hiccup');
      }
      const columns = zones.map(() => []);
      // Place the anchored interfaces first. Overflow protection and support blocks
      // prefer an adjacent column, preserving control and power chain order.
      const priority = ['startup', 'power', 'pg', 'ctrl', 'feedback', 'driver', 'sense', 'bias', 'arbiter', 'mode', 'monitor', 'hiccup'];
      const weight = (node) => priority.indexOf(node.role) < 0 ? priority.length : priority.indexOf(node.role);
      for (const node of [...nodes].sort((a, b) => weight(a) - weight(b))) {
        const preferred = zones.findIndex((zone) => zone.includes(node.role));
        const col = zones.map((_, i) => i).filter((i) => columns[i].length < rows)
          .sort((a, b) => Math.abs(preferred - a) - Math.abs(preferred - b))[0];
        node.col = col;
        columns[col].push(node);
      }
      const order = ['startup', 'power', 'feedback', 'bias', 'ctrl', 'driver', 'mode', 'sense', 'monitor',
        'aux', 'controlAux', 'powerAux', 'hiccup', 'arbiter', 'pg'];
      for (const column of columns) {
        column.sort((a, b) => order.indexOf(a.role) - order.indexOf(b.role));
        column.forEach((node, i) => {
          const slot = ['pg', 'arbiter'].includes(node.role) ? rows - 1 : node.role === 'ctrl' ? 1 : 0;
          node.row = Math.min(rows - column.length + i, Math.max(slot, i ? column[i - 1].row + 1 : 0));
        });
      }
    }
    for (const node of nodes) {
      node.x = 464 + (node.col - (cols - 1) / 2) * dx;
      node.y = 62 + dieH / 2 + (node.row - (rows - 1) / 2) * dy;
    }
    return { nodes, cols, rows, w, height, dx, dy, dieH };
  }

  function classifyArchFlows(flows, nodes) {
    const byId = new Map(nodes.map((node) => [node.block.id, node]));
    const chain = new Set(['startup>ctrl', 'bias>feedback', 'bias>ctrl', 'feedback>ctrl', 'ctrl>mode', 'mode>ctrl',
      'mode>driver', 'ctrl>driver', 'driver>power', 'ctrl>power', 'power>sense', 'sense>driver', 'sense>ctrl',
      'feedback>pg', 'bias>pg', 'power>feedback']);
    const edges = flows.map((flow) => ({ flow, a: byId.get(flow.from), b: byId.get(flow.to),
      prefix: flow.label?.trim().split(/[\s/／:：]/)[0] })).filter(({ a, b }) => a && b && a !== b);
    for (const edge of edges) {
      const { a, b, prefix, flow } = edge;
      edge.distance = Math.abs(a.col - b.col) + Math.abs(a.row - b.row);
      const outgoing = edges.filter((e) => e.a === a);
      const broadcast = outgoing.filter((e) => ['control', 'analog', 'protect'].includes(e.flow.kind)).length >= 3
        || prefix && outgoing.filter((e) => e.prefix === prefix).length >= 3;
      const faultBus = b.role === 'arbiter' && flow.kind === 'protect'
        && edges.filter((e) => e.b === b && e.flow.kind === 'protect').length >= 3;
      edge.bus = broadcast || faultBus;
      edge.trunk = flows.length <= 8 || !edge.bus && (chain.has(a.role + '>' + b.role)
        || a.role === 'sense' && b.role === 'hiccup' && edge.distance === 1);
    }
    // Retain a readable path for less conventional architectures with few recognizable PMIC roles.
    const ordered = edges.sort((a, b) => a.distance - b.distance);
    let count = edges.filter((e) => e.trunk).length;
    for (const edge of ordered) {
      if (count >= 6) break;
      if (!edge.trunk && !edge.bus && edge.flow.kind !== 'protect' && edge.distance <= 2) {
        edge.trunk = true;
        count++;
      }
    }
    return ordered.sort((a, b) => Number(b.trunk) - Number(a.trunk));
  }

  // Each segment is either a short port stub or lies in a gutter. Parallel nets
  // share neither a port nor a lane until all available tracks have been used.
  function routeArchFlows(edges, { cols, rows, w, height, dx, dy }) {
    const tracks = new Map(), diagonals = new Set();
    function track(key, offsets) {
      const used = tracks.get(key) || new Set();
      if (used.size === offsets.length) used.clear();
      const offset = offsets.find((value) => !used.has(value));
      used.add(offset);
      tracks.set(key, used);
      return offset;
    }
    const lane = (key, side = 0) => track(key, side ? [-14, -5, 5, 14].map((d) => d * side) : [-5, 5, -14, 14]);
    function port(node, axis, side, towards = 0) {
      const span = axis === 'x' ? w / 4 * (towards || -1) : 13 * side;
      return node[axis] + track([node.row, node.col, axis, side].join(':'), [span, -span, span * 1.7, -span * 1.7]);
    }
    for (const edge of edges) {
      const { a, b } = edge, dc = b.col - a.col, dr = b.row - a.row;
      const sx = Math.sign(dc), sy = Math.sign(dr);
      const startX = a.x + sx * w / 2, endX = b.x - sx * w / 2;
      const startY = a.y + sy * height / 2, endY = b.y - sy * height / 2;
      // Opposite diagonals must cross at right angles, never share the same stubs.
      const diagonal = Math.abs(dr) === 1 && Math.abs(dc) === 1;
      const junction = (a.col + b.col) + ':' + (a.row + b.row);
      if (edge.distance === 1) {
        const key = sx ? 'row' + a.row + ':' + Math.min(a.col, b.col) : 'col' + a.col + ':' + Math.min(a.row, b.row);
        const offset = track(key, [0, -14, 14, -24, 24]);
        edge.points = sx ? [[startX, a.y + offset], [endX, b.y + offset]]
          : [[a.x + offset, startY], [b.x + offset, endY]];
      } else if (Math.abs(dr) <= 1 && !(diagonal && diagonals.has(junction))) {
        if (diagonal) diagonals.add(junction);
        const side = sy || (a.row === rows - 1 ? -1 : 1), enter = sy ? -sy : side;
        const y = a.y + side * dy / 2 + lane('h' + (a.row + side / 2), diagonal ? side : 0);
        const x1 = port(a, 'x', side, sx), x2 = port(b, 'x', enter, -sx);
        edge.points = [[x1, a.y + side * height / 2], [x1, y], [x2, y], [x2, b.y + enter * height / 2]];
      } else {
        const side = sx || (a.col === cols - 1 || a.col > 0 && a.role === 'arbiter' ? -1 : 1);
        const x = a.x + side * dx / 2 + lane('v' + (a.col + side / 2), side);
        const y1 = port(a, 'y', side);
        if (Math.abs(dc) <= 1) {
          const enter = sx ? -sx : side, y2 = port(b, 'y', enter);
          edge.points = [[a.x + side * w / 2, y1], [x, y1], [x, y2], [b.x + enter * w / 2, y2]];
        } else {
          const y = b.y - sy * dy / 2 + lane('h' + (b.row - sy / 2)), x2 = port(b, 'x', -sy);
          edge.points = [[startX, y1], [x, y1], [x, y], [x2, y], [x2, endY]];
        }
      }
    }
  }

  function archTextWidth(value, size) {
    return Array.from(value).reduce((sum, c) => sum + (/[ -~µ]/.test(c) ? .65 : 1), 0) * size;
  }

  function archBlockName(x, y, name, width) {
    const chars = Array.from(name), lines = [name];
    if (archTextWidth(name, 12.5) > width && chars.length > 1) {
      let best = Infinity;
      for (let i = 1; i < chars.length; i++) {
        const left = chars.slice(0, i).join(''), right = chars.slice(i).join('');
        const longest = Math.max(archTextWidth(left, 12.5), archTextWidth(right, 12.5));
        const boundary = /\s$/.test(left) || /^[与及和／/（]/.test(right)
          || /[A-Za-z0-9]/.test(chars[i - 1]) !== /[A-Za-z0-9]/.test(chars[i]);
        const cost = longest + Math.max(0, longest - width) * 2 + (boundary ? 0 : 32);
        if (cost < best) {
          best = cost;
          lines.splice(0, 2, left, right);
        }
      }
    }
    const spans = lines.map((line, i) => {
      const fit = archTextWidth(line, 12.5) > width ? ` textLength="${width}" lengthAdjust="spacingAndGlyphs"` : '';
      return `<tspan x="${x}" y="${y + (i - (lines.length - 1) / 2) * 17}"${fit}>${h(line)}</tspan>`;
    });
    return `<text class="arch-block-name">${spans.join('')}</text>`;
  }

  function archFlowLayers(edges, layout, activeBlockId) {
    const { nodes, w, height, dy: pitch, dieH } = layout;
    routeArchFlows(edges, layout);
    const boxes = nodes.map(({ x, y }) => ({ x, y, w, h: height }));
    const segments = [];
    for (const edge of edges) {
      const { points } = edge;
      for (let i = 1; i < points.length; i++) {
        const [x, y] = points[i], [px, py] = points[i - 1];
        segments.push({ edge, left: Math.min(x, px) - 2, right: Math.max(x, px) + 2,
          top: Math.min(y, py) - 11, bottom: Math.max(y, py) + 11 });
      }
      const [x, y] = points.at(-1), [px, py] = points.at(-2);
      boxes.push({ x: x - 4 * Math.sign(x - px), y: y - 4 * Math.sign(y - py), w: 8, h: 8 });
    }
    // Index the flat list by horizontal bands, preserving wire order and sharing
    // the same bounds when a long vertical segment spans multiple bands.
    const band = (y) => Math.floor(y / 32), bands = [];
    for (const s of segments) {
      for (let k = band(s.top); k <= band(s.bottom); k++) (bands[k] ??= []).push(s);
    }
    const labels = [], paths = [];
    // Place primary labels first, then reserve their entire pill bounds in all views.
    function caption({ points, flow, trunk }, attrs, focus) {
      const text = flow.label?.trim();
      if (!text) return '';
      const compactSlash = text.replace(/([A-Za-z0-9_+-])\s*([/／])\s*([A-Za-z0-9_+-])/g, '$1/$3');
      const name = compactSlash.match(/^[A-Za-z][\w/／+-]*(?=\s)/)?.[0] || compactSlash;
      const natural = Math.ceil(archTextWidth(name, 11)) + 12;
      const spans = points.slice(1).map(([x, y], i) => {
        const [px, py] = points[i];
        return { x: (x + px) / 2, y: (y + py) / 2, dx: x - px, dy: y - py, length: Math.abs(x - px) + Math.abs(y - py) };
      }).sort((a, b) => b.length - a.length);
      const fits = (x, y, width) => x - width / 2 > 162 && x + width / 2 < 766 && y > 73 && y < 51 + dieH
        && boxes.every((box) => Math.abs(x - box.x) >= (box.w + width) / 2 + 3 || Math.abs(y - box.y) >= box.h / 2 + 11);
      function pill(x, y, width) {
        boxes.push({ x, y, w: width, h: 18 });
        const fit = width < natural ? ` textLength="${width - 10}" lengthAdjust="spacingAndGlyphs"` : '';
        return `<g class="arch-flow-caption${focus}" ${attrs}><title>${h(text)}</title>
          <rect class="arch-label-bg" x="${x - width / 2}" y="${y - 9}" width="${width}" height="18" rx="4"/>
          <text class="arch-flow-label" x="${x}" y="${y + 4}"${fit}>${h(name)}</text></g>`;
      }
      let best;
      function consider(x, y, width, cost) {
        if (cost >= (best?.cost ?? Infinity) || !fits(x, y, width)) return;
        // Keep crossing wires (especially the arrowheads) visible under both filters.
        const left = x - width / 2, right = x + width / 2;
        let counted;
        for (const s of bands[band(y)] || []) {
          if (y <= s.top || y >= s.bottom || right <= s.left || left >= s.right ||
              s.edge === counted || s.edge.flow === flow) continue;
          counted = s.edge; // Consecutive segments of one wire incur a single penalty.
          cost += trunk && !counted.trunk ? 24 : 45;
          if (best && cost >= best.cost) return;
        }
        if (!best || cost < best.cost) best = { x, y, width, cost };
      }
      const compact = natural <= 56 ? Math.min(natural, 42) : Math.min(Math.ceil(natural * .82), 116);
      for (const width of new Set([Math.min(natural, 142), compact])) {
        for (const { x, y, dx, dy, length } of spans) {
          const penalty = Math.min(142, natural) - width + (length < 32 ? 35 : 0);
          const steps = Math.floor((length - 16) / 12);
          // Pull long vertical net names towards their receivers, away from the modulator.
          const preferred = Math.abs(dy) > 2 * pitch ? (length - pitch) / 12 : 0;
          for (let step = -steps; step <= steps; step++) {
            const cx = x + Math.sign(dx) * step * 6, cy = y + Math.sign(dy) * step * 6;
            const cost = penalty + Math.abs(step - preferred) + (length < spans[0].length ? 8 : 0);
            for (const side of [-1, 1]) {
              consider(cx + (dy ? side * (width / 2 + 5) : 0), cy + (dx ? side * 13 : 0), width, cost);
            }
            if (length >= (dx ? width + 24 : 46)) consider(cx, cy, width, cost + 10 + (dy && width > 80 ? Math.max(0, step + 2) : 0));
          }
        }
      }
      // A saturated channel may need the nearest free space beside the port.
      if (!best || best.cost > 35) {
        const width = Math.min(natural, 112);
        for (const { x, y } of spans) {
          for (let d = 10; d <= 90; d += 5) {
            for (const side of [-1, 1]) {
              consider(x, y + side * d, width, 26 + d / 3);
              consider(x + side * d, y, width, 26 + d / 3);
            }
          }
        }
      }
      return best ? pill(best.x, best.y, best.width) : '';
    }
    for (const edge of edges) {
      const { flow, points, trunk } = edge;
      const focus = flow.from === activeBlockId || flow.to === activeBlockId ? ' is-active' : '';
      const attrs = `data-from="${h(flow.from)}" data-to="${h(flow.to)}" data-trunk="${trunk}"`;
      const d = points.map(([x, y], i) => !i ? `M${x} ${y}` : x === points[i - 1][0] ? 'V' + y : 'H' + x).join('');
      paths.push(`<g class="arch-svg-flow${focus}" ${attrs} data-kind="${h(flow.kind)}">
        <title>${h(flow.label)}</title><path${/待核/.test(flow.label) ? ' class="arch-wire-inferred"' : ''} d="${d}" marker-end="url(#arch-arrow)"/></g>`);
      labels.push(caption(edge, attrs, focus));
    }
    return paths.join('') + labels.join('');
  }

  // Geometry and all SVG references are local. Model output is text, never SVG markup or paths.
  const archSvgCache = new Map();
  function renderArchSvg(topology, interactive = true, {
    allowEdgeToggle = interactive, projectId = '', rev = '', activeBlockId = '',
  } = {}) {
    const warning = '此版拓扑结构数据异常，已跳过框图渲染，不影响正文与知识卡查阅。';
    try {
      const key = JSON.stringify([projectId, rev, topology, activeBlockId, interactive, allowEdgeToggle]);
      let html = archSvgCache.get(key);
      if (html) archSvgCache.delete(key);
      else {
        const clean = cleanArchTopology(topology);
        if (!clean.blocks.length && !clean.pins.length && !Object.keys(clean.application).length) return note(warning, true);
        html = drawArchSvg(clean, interactive, allowEdgeToggle, activeBlockId);
        if (archSvgCache.size >= 16) archSvgCache.delete(archSvgCache.keys().next().value);
      }
      archSvgCache.set(key, html);
      return html;
    } catch {
      return note(warning, true);
    }
  }

  function archTopologyKind({ title, blocks, pins }) {
    // A switch node or switching frequency alone does not specify which side stores energy.
    const has = (re) => pins.some((pin) => re.test(pin.name) && !/待核|未确认|待确认|未知/.test(pin.desc));
    const switching = has(/^(SW|LX)$/i), output = has(/^(VOUT|OUT)$/i);
    if (/电荷泵|充电泵|开关电容|多路|多轨|多输出|多通道|charge[- ]?pump|multi[- ]?(?:rail|output)/i.test(title) ||
        pins.filter((p) => /^V?OUT[_ -]?\d*$/i.test(p.name)).length > 1) return 'generic';
    function identify(text) {
      if (/buck[\s_\/‐‑–—-]*boost|升\/?降压|降\/?升压/i.test(text)) return 'buck_boost';
      const kinds = [/buck|降压/i.test(text) && 'buck', /boost|升压/i.test(text) && 'boost',
        /\bldo\b|linear regulator|线性(?:稳压|调整)|低压差稳压/i.test(text) && 'ldo'].filter(Boolean);
      return kinds.length > 1 ? 'generic' : kinds[0];
    }
    const kind = identify(title) || identify(blocks.map((b) => b.name).join(' '));
    if (kind === 'buck_boost') return kind; // Several incompatible external networks are possible.
    if (kind === 'ldo' && output && !switching) return kind;
    if ((kind === 'buck' || kind === 'boost') && switching) return kind;
    return 'generic';
  }

  function drawArchSvg(clean, interactive, allowEdgeToggle, activeBlockId = '') {
    const { application: app, blocks, flows, pins } = clean;
    const kind = archTopologyKind(clean);
    const buck = kind === 'buck', boost = kind === 'boost', neutral = kind === 'generic' || kind === 'buck_boost';
    const layout = archLayout(blocks);
    const { nodes, rows, w, height } = layout;
    const groups = { power: '功率', control: '控制', analog: '模拟', protect: '保护' };
    const title = clean.title || '典型应用原理图与芯片模块框图';
    // Keep the full label on hover. Budget an em per CJK glyph and less for ASCII.
    function label(x, y, value, width, cls = '', size = 12) {
      const text = String(value || '').trim();
      if (!text) return '';
      let used = 0, count = 0;
      for (const c of text) {
        used += /[ -~µ]/.test(c) ? .62 : 1;
        if (used * size > width) break;
        if ((used + 1) * size <= width) count++;
      }
      const shown = used * size <= width ? text : short(text, Math.max(count, width >= size ? 1 : 0));
      return `<text class="${cls}" x="${x}" y="${y}">${shown === text ? '' : `<title>${h(text)}</title>`}${h(shown)}</text>`;
    }
    const wire = (d, inferred = false) => `<path class="arch-wire${inferred ? ' arch-wire-inferred' : ''}" d="${d}"/>`;
    const ground = (x, y) => wire(`M${x - 14} ${y}h28m-23 5h18m-13 5h8`, !pgnd) + label(x, y + 28, pgnd?.name || '地 · 待核', 68);
    const terminal = (x, y) => `<circle class="arch-terminal" cx="${x}" cy="${y}" r="4"/>`;
    const dot = (x, y) => `<circle class="arch-junction" cx="${x}" cy="${y}" r="3.5"/>`;
    const pad = (x, y, pin) => pin ? `<rect class="arch-pad" x="${x - 6}" y="${y - 6}" width="12" height="12" rx="2">
      <title>${h([pin.name, pin.desc].filter(Boolean).join(' · '))}</title></rect>` : '';

    // Reserve the application nets, then space the remaining package pads by side.
    const spare = new Set(pins);
    function net(pattern) {
      if (neutral) return;
      const pin = pins.find((p) => pattern.test(p.name));
      spare.delete(pin);
      return pin;
    }
    const vin = net(/^(VIN|IN)$/i) || (pmic ? net(/^(PVIN|VBAT|VDD_IN)$/i) : undefined), sw = net(/^(SW|LX)$/i);
    const outPad = buck ? sw : net(/^(VOUT|OUT)$/i);
    const fb = net(/^(FB|VOS|FB\s*\/\s*VOS)$/i), pg = net(pmic ? /^(PG|PGOOD|POK)$/i : /^(PG|PGOOD)$/i);
    const pgnd = net(/^(P?GND|AGND|VSS)$/i);
    const inputs = [net(/^EN$/i), net(/^MODE\b/i)].filter(Boolean);
    const sides = { left: inputs, right: [], top: [], bottom: pgnd ? [pgnd] : [] };
    for (const pin of spare) (Object.hasOwn(sides, pin.side) ? sides[pin.side] : sides.left).push(pin);
    const dieH = Math.max(layout.dieH, 183 + Math.max(sides.left.length, sides.right.length) * 24);
    for (const node of nodes) node.y += (dieH - layout.dieH) / 2;
    layout.dieH = dieH;
    const dieBottom = 62 + dieH, fbY = dieBottom - 66, pgY = dieBottom - 25;
    const sidePads = (side, left) => sides[side].map((pin, i, list) => {
      const x = left ? 160 : 768, end = left ? 66 : 842;
      const y = neutral ? 85 + (i + .5) * (dieH - 46) / list.length
        : (left ? 221 : 133) + (i + .5) * (dieH - 183) / list.length;
      return wire(`M${x} ${y}H${end}`, !Object.hasOwn(sides, pin.side)) + terminal(end, y) + pad(x, y, pin)
        + label((end + x) / 2, y - 7, pin.name, Math.abs(end - x) - 6);
    }).join('');
    const railPads = (side, top) => sides[side].map((pin, i, list) => {
      const spacing = 550 / list.length, x = 189 + (i + .5) * spacing;
      return pad(x, top ? 62 : dieBottom, pin) + (pin === pgnd ? wire(`M${x} ${dieBottom + 6}v16`) + ground(x, dieBottom + 22)
        : label(x, top ? 48 : dieBottom + 25, pin.name, spacing - 5));
    }).join('');

    const edges = classifyArchFlows(flows, nodes);
    const diagram = nodes.map((node) => {
      const { x, y, block } = node;
      const incoming = edges.filter((e) => !e.trunk && e.b === node).length;
      const outgoing = edges.filter((e) => !e.trunk && e.a === node).length;
      const badge = outgoing >= 3 ? '⇢ 广播×' + outgoing : incoming >= 3 ? '⇠ 汇总×' + incoming
        : incoming + outgoing ? (incoming && outgoing ? '⇄ ' : incoming ? '⇠ ' : '⇢ ') + (incoming + outgoing) : '';
      const detail = rows === 1 && block.summary;
      const signals = block.signals;
      const active = block.id === activeBlockId;
      const action = interactive ? `tabindex="0" role="button" data-do="selectArchBlock" data-key="${h(block.id)}" aria-pressed="${active}"` : '';
      const footY = y + (rows === 1 ? 32 : 20), badgeW = badge ? (badge.length > 5 ? 64 : 34) : 0;
      const textWidth = w - 14 - badgeW;
      const shown = [];
      for (const signal of signals) {
        if (archTextWidth([...shown, signal].join(' · '), 11) > textWidth) break;
        shown.push(signal);
      }
      const badgeX = x + (shown.length ? (w - badgeW) / 2 - 6 : 0);
      return `<g class="arch-svg-block${active ? ' is-active' : ''}" ${action} data-group="${h(block.group)}" aria-label="${h(block.name)}">
        <title>${h([block.name, block.summary, signals.join(' · ')].filter(Boolean).join(' · '))}</title>
        <rect x="${x - w / 2}" y="${y - height / 2}" width="${w}" height="${height}" rx="7"/>
        ${archBlockName(x, y + (detail ? -23 : signals.length || badge ? -5 : 4), block.name, w - 20)}
        ${detail ? label(x, y + 6, detail, w - 12) : ''}
        ${label(x - badgeW / 2, footY + 4, shown.join(' · '), textWidth, 'arch-block-signals', 11)}
        ${badge ? `<g class="arch-bus-badge"><title>${incoming} 条输入 · ${outgoing} 条输出${interactive ? '，点击展开' : ''}</title>
          <rect x="${badgeX - badgeW / 2}" y="${footY - 9}" width="${badgeW}" height="18" rx="9"/>
          <text x="${badgeX}" y="${footY + 4}">${badge}</text></g>` : ''}</g>`;
    }).join('');
    const routes = archFlowLayers(edges, layout, activeBlockId);
    const trunkCount = edges.filter((edge) => edge.trunk).length;
    const showTrunk = (interactive || allowEdgeToggle) && trunkCount > 0;
    const modes = allowEdgeToggle && flows.length ? `<div class="arch-edge-modes" role="group" aria-label="信号连线视图">
      ${btn('setArchEdgeMode', showTrunk ? '精简主干（默认）' : '无主干连线', 'trunk', 'mini',
        showTrunk ? 'aria-pressed="true"' : 'aria-pressed="false" disabled')}
      ${btn('setArchEdgeMode', '全部连线', 'all', 'mini', `aria-pressed="${!showTrunk}"`)}</div>` : '';
    const legend = Object.entries(groups).map(([group, name], i) => {
      const x = 28 + i % 2 * 66, y = dieBottom + 15 + Math.floor(i / 2) * 23;
      return `<g class="arch-legend" data-group="${group}"><circle cx="${x}" cy="${y}" r="4"/>
        ${label(x + 23, y + 4, name, 40)}</g>`;
    }).join('');
    const coil = 'a9 9 0 0 1 18 0'.repeat(4);
    const unsureL = !app.inductor || /待核|待定|未知/.test(app.inductor);
    const inductor = app.inductor && !/^L\b/i.test(app.inductor) ? 'L · ' + app.inductor : app.inductor || 'L · 待核';
    const input = boost ? `
        ${wire('M22 112H64' + coil + 'H160', unsureL)}
        ${wire('M32 112V147M18 147H46M18 155H46M32 155V179', true)}
        ${terminal(22, 112)}${dot(32, 112)}${ground(32, 179)}${label(80, 155, 'CIN', 50)}
        ${vin ? wire('M54 112V185H160') + dot(54, 112) + pad(160, 185, vin) : ''}
        ${pad(160, 112, sw)}${label(142, 97, sw.name, 36, 'arch-net')}${label(34, 97, 'VIN', 56, 'arch-net')}
        ${label(82, 50, app.vin, 151)}${label(82, 73, inductor, 151)}` : `
        ${wire('M22 112H160', !vin)}${wire('M62 112V147M48 147H76M48 155H76M62 155V179', true)}
        ${terminal(22, 112)}${dot(62, 112)}${pad(160, 112, vin)}${ground(62, 179)}
        ${label(119, 100, vin?.name || 'VIN · 待核', 80, 'arch-net')}${label(82, 71, app.vin, 151)}
        ${label(102, 155, 'CIN', 50)}`;
    const missing = kind === 'ldo' ? [!fb && 'FB / VOS', !pg && 'PG'].filter(Boolean) : [];
    const application = neutral ? label(900, dieBottom + 32,
      kind === 'buck_boost' ? '升降压 · 外部接法待核' : '拓扑或引脚待核 · 仅列已声明引脚', 254, 'arch-pending') : `
        ${input}
        ${buck ? wire('M768 112H780' + coil + 'H1018', unsureL) : wire('M768 112H1018', !outPad)}
        ${pad(768, 112, outPad)}${terminal(1018, 112)}${label(788, 94, outPad?.name, 48, 'arch-net')}
        ${buck ? label(901, 74, inductor, 252) : ''}
        ${label(963, 94, outPad ? 'VOUT' : 'VOUT · 待核', 100, 'arch-net')}${label(901, 51, app.vout, 252)}
        ${wire('M900 112V174M886 174H914M886 182H914M900 182V232', !app.cout || /待核/.test(app.cout))}
        ${wire('M982 112V151l-8 5 16 9 -16 9 16 9 -16 9 16 9 -8 5V232', true)}
        ${dot(900, 112)}${dot(982, 112)}${ground(900, 232)}${ground(982, 232)}
        ${label(939, 168, 'COUT', 58)}
        ${String(app.cout || '').replace(/^COUT\s*=?\s*/i, '').split(/[，,](.*)/, 2)
          .map((part, i) => i ? label(951, 280, part, 150) : label(941, 220, part, 74)).join('')}
        ${label(1009, 145, 'RLOAD', 52)}
        ${fb ? `<path class="arch-feedback arch-wire-inferred" d="M868 112V${fbY}H774" marker-end="url(#arch-arrow)"/>
          ${dot(868, 112)}${pad(768, fbY, fb)}${label(816, fbY - 12, fb.name, 100, 'arch-net')}` : ''}
        ${String(app.feedback || '').split(/[，,](.*)/, 2)
          .map((part, i) => label(952, fbY + 4 + i * 18, part, 156)).join('')}
        ${pg ? wire(`M768 ${pgY}H842`) + terminal(842, pgY) + pad(768, pgY, pg) + label(805, pgY - 9, pg.name, 76, 'arch-net') : ''}
        ${missing.length ? label(828, dieBottom + 36, '引脚未声明 · 待核', 118, 'arch-pending') +
          missing.map((pin, i) => label(922 + i * 75, dieBottom + 36, pin, 74, 'arch-pending')).join('') : ''}
        ${buck || boost ? label(898, dieBottom + 36, app.fsw && 'fSW · ' + app.fsw, 244) : ''}`;
    const zoom = pmic ? `<div class="arch-edge-modes arch-zoom" role="group" aria-label="架构图缩放">
      ${btn('zoomArch', '适配宽度', 'fit', 'mini', 'aria-pressed="true"')}
      ${btn('zoomArch', '100%', 'actual', 'mini', 'aria-pressed="false"')}
      ${btn('zoomArch', '－', 'out', 'mini', 'aria-label="缩小"')}
      ${btn('zoomArch', '＋', 'in', 'mini', 'aria-label="放大"')}</div>` : '';
    return `<div class="row">${interactive ? `<h2>${h(title)}</h2>` : ''}${modes}${zoom}</div>
    <div class="arch-diagram-wrap" data-topology="${kind}" data-edge-mode="${showTrunk ? 'trunk' : 'all'}">
      <svg viewBox="0 0 1040 ${dieH + 124}" role="group" aria-label="${h(title)}">
        <title>${h(title)}</title>
        <defs>
          <pattern id="arch-grid" patternUnits="userSpaceOnUse" width="16" height="16">
            <circle cx="8" cy="8" r=".85"/>
          </pattern>
          <marker id="arch-arrow" markerUnits="userSpaceOnUse" markerWidth="8" markerHeight="8" refX="8" refY="4" orient="auto">
            <path d="M0 0L8 4 0 8Z"/>
          </marker>
        </defs>
        ${label(85, 24, neutral ? '封装引脚' : '输入电路', 150, 'arch-zone')}
        ${label(463, 24, '芯片内部功能模块与信号流框图', 540, 'arch-zone')}
        ${label(898, 24, neutral ? '封装引脚' : '输出功率级', 210, 'arch-zone')}
        <rect class="arch-die" x="160" y="62" width="608" height="${dieH}" rx="13"/>
        <rect fill="url(#arch-grid)" x="160" y="62" width="608" height="${dieH}" rx="13"/>
        ${railPads('top', true)}
        ${railPads('bottom', false)}${sidePads('left', true)}${sidePads('right', false)}
        ${application}${legend}
        ${routes}${diagram}
      </svg></div>
      <div class="arch-diagram-note"><span>虚线为推断，连接与参数待核</span>
        <output aria-live="polite">适配宽度</output></div>`;
  }
  function captureArchDiagram(root) {
    const wrap = root?.querySelector('.arch-diagram-wrap');
    if (!wrap) return;
    return { wrap, scrollLeft: wrap.scrollLeft, scrollTop: wrap.scrollTop,
      activeBlockId: wrap.querySelector('.arch-svg-block.is-active')?.dataset.key };
  }
  // Keep the controls, SVG and zoom readout together. Reusing the live nodes also
  // keeps drag handlers and avoids parsing thousands of SVG elements on each poll.
  function archDiagramView(a, previous, pendingBlock) {
    const projectId = project(), signature = JSON.stringify([projectId, a.topology]);
    const reuse = previous?.wrap.archSignature === signature;
    const activeBlockId = pendingBlock || (reuse && previous.activeBlockId) || '';
    return {
      activeBlockId,
      html: reuse ? '<template data-arch-resume></template>' :
        renderArchSvg(a.topology, true, { projectId, rev: a.rev, activeBlockId }),
      mount(root) {
        if (reuse) {
          const { wrap, scrollLeft, scrollTop } = previous;
          root.querySelector('[data-arch-resume]').replaceWith(wrap.previousElementSibling, wrap, wrap.nextElementSibling);
          wrap.scrollLeft = scrollLeft;
          wrap.scrollTop = scrollTop;
        } else {
          const wrap = root.querySelector('.arch-diagram-wrap');
          if (wrap) wrap.archSignature = signature;
        }
      },
    };
  }
  function zoomArch(button, action) {
    const wrap = button.closest('.mod-arch-diagram, .arch-schematic, .archive-architecture, .cockpit-signal-flow')?.querySelector('.arch-diagram-wrap');
    if (!wrap) return;
    const svg = wrap.querySelector('svg'), width = svg.viewBox.baseVal.width;
    const fit = action === 'fit', before = svg.getBoundingClientRect();
    const scale = action === 'actual' ? 1 :
      Math.max(.2, Math.min(4, before.width / width * (action === 'in' ? 1.25 : .8)));
    const centerX = (wrap.scrollLeft + Math.min(before.width, wrap.clientWidth) / 2) / before.width;
    const centerY = (wrap.scrollTop + wrap.clientHeight / 2) / before.height;
    wrap.classList.toggle('is-zoomed', !fit);
    wrap.style.setProperty('--arch-width', fit ? '' : width * scale + 'px');
    const after = svg.getBoundingClientRect();
    wrap.scrollLeft = fit ? 0 : centerX * after.width - wrap.clientWidth / 2;
    wrap.scrollTop = fit ? 0 : centerY * after.height - wrap.clientHeight / 2;
    wrap.nextElementSibling.querySelector('output').textContent = fit ? '适配宽度' :
      Math.round(scale * 100) + '%' + (wrap.scrollWidth > wrap.clientWidth || wrap.scrollHeight > wrap.clientHeight ? ' · 拖动平移' : '');
    for (const item of button.parentElement.querySelectorAll('[aria-pressed]'))
      item.setAttribute('aria-pressed', String(item.dataset.key === (fit ? 'fit' : scale === 1 ? 'actual' : '')));
    if (!wrap.onpointerdown) wrap.onpointerdown = (event) => {
      if (event.button !== 0 || !event.isPrimary || !wrap.matches('.is-zoomed') ||
          wrap.scrollWidth <= wrap.clientWidth && wrap.scrollHeight <= wrap.clientHeight) return;
      const { pointerId, clientX, clientY } = event, { scrollLeft, scrollTop } = wrap;
      // Capture only after a drag starts so a tap can still select a module.
      wrap.onpointermove = (move) => {
        if (move.pointerId !== pointerId) return;
        const x = clientX - move.clientX, y = clientY - move.clientY;
        if (!wrap.hasPointerCapture(pointerId)) {
          if (Math.hypot(x, y) < 4) return;
          wrap.setPointerCapture(pointerId);
          wrap.classList.add('is-panning');
        }
        wrap.scrollLeft = scrollLeft + x;
        wrap.scrollTop = scrollTop + y;
      };
      wrap.onpointerup = wrap.onpointercancel = wrap.onpointerleave = () => {
        wrap.classList.remove('is-panning');
        wrap.onpointermove = wrap.onpointerup = wrap.onpointercancel = wrap.onpointerleave = null;
      };
    };
  }
  function syncProjectPicker() {
    const picker = $('project');
    if (document.activeElement === picker) return;
    const selected = state.project?.id || '';
    const options = state.projects.length ? state.projects : [{ id: '', name: '创建第一个项目' }];
    const same = picker.options.length === options.length && options.every(({ id, name }, i) =>
      picker.options[i].value === id && picker.options[i].textContent === name);
    if (!same) picker.innerHTML = options.map((item) => option(item.id, item.name, selected)).join('');
    if (picker.value !== selected) picker.value = selected;
    picker.disabled = !state.project;
  }
  $('project').addEventListener('blur', syncProjectPicker);
  function updateProfileChip() {
    let chip = $('profileChip');
    if (!chip) {
      chip = document.createElement('button');
      chip.type = 'button';
      chip.id = 'profileChip';
      chip.className = 'ghost mini pmic-profile-chip';
      chip.dataset.do = 'openProjectProfile';
      chip.setAttribute('aria-haspopup', 'dialog');
      $('goalWrap').after(chip);
    }
    chip.hidden = !project();
    const profile = state.projectProfile, code = profile?.targetPdk?.code;
    const alerts = [profile?.pdkUpdateAvailable && '有新版工艺待核',
      state.cadenceWatch?.status === 'changed' && 'Cadence 库有变更'].filter(Boolean);
    chip.classList.toggle('has-update', !!alerts.length);
    chip.textContent = '🧬 ' + (code ? '档案 · ' + code : '项目档案');
    chip.title = ['项目档案', code, ...alerts].filter(Boolean).join(' · ');
    chip.setAttribute('aria-label', chip.title);
  }
  function targetPdkSelect(profiles, selected = '') {
    return `<select name="targetPdkId" aria-label="目标工艺库">${option('', '不指定工艺', selected)}${profiles.map((p) =>
      option(p.id, [p.code, p.name, 'R' + p.rev, p.archived && '已归档',
        p.visibility === 'local_only' && '仅本机'].filter(Boolean).join(' · '), selected)).join('')}</select>`;
  }
  function pdkRevisionLabel() {
    const rev = state.projectProfile?.latestPdkRev;
    return rev ? `有新版 R${rev} 待核` : '有新版待核';
  }
  const cadenceChecks = pmic ? new Map() : null;
  const cadenceBusy = pmic ? new Set() : null;
  const profileWritable = () => !projectReadOnly() && canApproveKnowledge();
  function cadenceIdentity() {
    return state.projectCadence?.environmentIdentity || state.projectProfile?.environmentIdentity;
  }
  function cadenceDiff(watch) {
    const changes = [
      ['+ 新增', watch.addedCells], ['~ 修改', watch.modifiedCells],
      ['− 移除', watch.removedCells], ['本机导出原件更新', watch.changedLocalFiles],
    ];
    return changes.filter(([, rows]) => rows?.length).map(([label, rows]) =>
      `<div><b>${label} ${rows.length}</b>　${rows.map((r) =>
        h(typeof r === 'string' ? r : [r.name || r.title || r.reviewId, r.views?.join(' / ') || r.kind].filter(Boolean).join(' · '))).join('，')}</div>`).join('');
  }
  function cadenceStatus() {
    const watch = state.cadenceWatch, changed = watch?.status === 'changed';
    const mismatch = cadenceIdentity() && cadenceIdentity() !== state.cadenceEnv?.environmentIdentity;
    const label = { changed: '发现变更', clean: '快照一致', error: '检测失败', unknown: '待核对',
      env_mismatch: '环境已变化', unbound: '未绑定' }[watch?.status];
    const status = mismatch ? '环境已变化，请重新切入并确认绑定' :
      [label, watch?.summary, watch?.checkedAt && smallDate(watch.checkedAt)].filter(Boolean).join(' · ');
    return `<div class="${changed || mismatch ? 'amber' : 'muted'}">${h(status || '尚未检测')}</div>
      ${changed ? `<div class="pmic-cadence-diff">${cadenceDiff(watch)}</div>` : ''}
      <div class="buttonbar">${mismatch ? '' : btn('checkCadenceUpdates', '🔄 检测库变更', '', 'secondary mini')}
      ${changed && !mismatch && profileWritable() ? btn('acceptObservedScan', '确认同步快照', '', 'primary mini') : ''}</div>`;
  }
  function updateCadenceStatus() {
    if ($('panel').open && $('profileCadenceStatus')) $('profileCadenceStatus').innerHTML = cadenceStatus();
    const busy = cadenceBusy.has(project());
    for (const button of document.querySelectorAll('[data-do=checkCadenceUpdates], [data-do=acceptObservedScan]')) {
      button.disabled = busy;
      if (button.dataset.do === 'checkCadenceUpdates') button.textContent = busy ? '正在检测…' : '🔄 检测库变更';
    }
  }
  // Only an explicit profile open or a check button may initiate a scan. Never scan from bar/render/poll.
  async function checkCadenceUpdates(force) {
    const projectId = project(), epoch = projectEpoch, identity = cadenceIdentity();
    if (!pmic || !projectId || !state.projectCadence?.lib || cadenceBusy.has(projectId)) return;
    const matches = identity && identity === state.cadenceEnv?.environmentIdentity;
    if (identity && !matches) {
      if (force) tell('Cadence 环境已变化，请重新切入并确认绑定。');
      return;
    }
    if (!force && (!matches || window.__awHasDraft?.() || state.cadenceWatch?.status === 'changed' ||
      Date.now() - (cadenceChecks.get(projectId) || 0) < 120000)) return;
    cadenceChecks.set(projectId, Date.now());
    cadenceBusy.add(projectId);
    updateCadenceStatus();
    const current = () => !stopped && projectEpoch === epoch && project() === projectId &&
      identity === cadenceIdentity() && (!identity || identity === state.cadenceEnv?.environmentIdentity);
    try {
      const result = await post({ action: 'checkCadenceUpdates', projectId, force });
      if (!current() || result.projectId !== projectId) return;
      state.cadenceWatch = result.cadenceWatch;
      updateProfileChip();
      if ($('inboxRows') && !$('choiceSpot').contains(document.activeElement)) renderInbox();
      if (force && !$('profileCadenceStatus')?.closest('dialog[open]'))
        toast(result.cadenceWatch?.summary || '库变更检测已完成。');
    } catch (e) {
      if (force && current()) tell(e.message);
    } finally {
      cadenceBusy.delete(projectId);
      if (current()) updateCadenceStatus();
    }
  }
  function profilePlan({ cardPlan, budgetImpact, targetPdk, references }) {
    const { mandatoryCharsBefore, mandatoryCharsAfter, defaultBudget, fitsDefaultBudget, warnings } = budgetImpact;
    const labels = { create: '新增', revise: '修订', activate: '启用', retire: '撤回', unchanged: '不变' };
    // Preview rows can omit tags. Resolve the linked PDK for each slot independently.
    const localCodes = localPdkTags(targetPdk || null);
    const refById = new Map([...(references || []), ...registryEntries('ref')].map((r) => [r.id, r]));
    const hasLocalTag = (tags) => (tags || []).some((t) =>
      t === 'NDA:仅本机' || (isPdkTag(t) && localCodes.has(pdkTagKey(t))));
    const localCard = (c, key) => {
      if (hasLocalTag(c.tags)) return true;
      if (c.slotKey?.startsWith('ref_lib:')) {
        const ref = refById.get(c.slotKey.slice(8));
        if (ref?.pdkCode && localCodes.has(pdkTagKey('PDK:' + ref.pdkCode))) return true;
      }
      if (key === 'retire' && c.cardId && hasLocalTag(card(c.cardId)?.tags)) return true;
      return targetPdk?.visibility === 'local_only' && (c.slotKey?.startsWith('pdk_rule:') || c.slotKey === 'pdk_devices');
    };
    const diff = Object.entries(labels).map(([key, label]) => {
      const rows = cardPlan[key] || [];
      if (!rows.length) return '';
      return `<details ${key === 'unchanged' ? '' : 'open'}><summary>${label} ${rows.length}</summary>
        ${rows.map((c) => `<div>${h(c.title || c.slotKey)} ${c.rev ? '· R' + h(c.rev) : ''}
          ${tag(c.slotKey?.startsWith('pdk_rule:') || c.kind === 'rule' ? '规格基线' : '项目经验', 'info')}
          ${localCard(c, key) ? tag('仅本机', 'warn') : ''}</div>`).join('')}</details>`;
    }).join('') || tag('与当前档案一致 · 无卡片变更');
    const localOnly = (w) => w.includes('仅本机') && /不会发送给模型|跳过|略过/.test(w);
    let notices = [...new Set(warnings || [])];
    const local = notices.filter(localOnly);
    if (local.length > 1) {
      const skipped = local.join(' ').match(/(?:跳过|略过)\s*(\d+)\s*张/)?.[1];
      const merged = '仅本机工艺资料不会发送给模型，' + (skipped ? `预算核算已跳过 ${skipped} 张卡片。` : '未计入必选预算。');
      notices = [...notices.filter((w) => !localOnly(w)), merged];
    }
    return `<h3>卡片变更预览</h3><div class="pmic-profile-plan">${diff}</div>
      <div class="${fitsDefaultBudget ? '' : 'amber'}">必带字符　${h(mandatoryCharsBefore)} → <b>${h(mandatoryCharsAfter)}</b>
        / ${h(defaultBudget)}（${fitsDefaultBudget ? '默认预算内' : '超出默认预算'}）</div>
      ${notices.map((w) => `<small class="amber">${h(w)}</small>`).join('')}`;
  }
  function openProjectProfile(draft = null) {
    if (!pmic || !project() || ($('panel').open && !discardPanel())) return;
    const profile = state.projectProfile || {}, binding = state.projectCadence;
    const selected = draft?.targetPdkId ?? profile.targetPdk?.id ?? '';
    const attached = draft?.referenceLibIds ?? (profile.references || []).map((r) => r.id);
    const pdks = activePdkProfiles(), refs = registryEntries('ref').filter((r) => !r.archived || attached.includes(r.id));
    // Preserve the project's snapshot selection even when the global entry was archived.
    if (selected && !pdks.some((p) => p.id === selected) && profile.targetPdk?.id === selected)
      pdks.push({ ...profile.targetPdk, archived: true });
    for (const r of profile.references || []) if (attached.includes(r.id) && !refs.some((x) => x.id === r.id))
      refs.push({ ...r, archived: true });
    const context = [binding?.lib, profile.topCell || binding?.topCell || binding?.cell, binding?.view].filter(Boolean).join(' / ');
    const writable = profileWritable();
    const body = `<div class="pmic-profile" id="projectProfile">
      <section><div class="row"><h3>项目目标 · R${h(state.project.rev)}</h3>
        ${btn('profileGoal', canEditGoal() ? '修订目标' : '查看目标', '', 'plain mini')}</div>
        <div>${h(short(state.project.goal, 126))}</div></section>
      <section><div class="row"><h3>目标工艺库（PDK）</h3>
        ${profile.pdkUpdateAvailable ? tag(pdkRevisionLabel(), 'warn') : ''}</div>
        ${profile.targetPdk ? `<small>已绑定 ${h(profile.targetPdk.code)} · R${h(profile.targetPdk.rev)}</small>` : ''}
        ${targetPdkSelect(pdks, selected)}
        <div class="buttonbar">${btn('profileRegister', '＋ 新建工艺库', 'pdk', 'plain mini')}
          ${btn('openGlobalPdkRegistry', '管理全局工艺与参考库 →', '', 'plain mini')}
          ${btn('previewProjectProfile', '预览变更', '', 'secondary mini')}</div></section>
      <section><h3>Cadence 工程绑定与变更状态</h3><b>${h(context || '未绑定工程')}</b>
        ${binding?.lib ? `<div id="profileCadenceStatus" aria-live="polite">${cadenceStatus()}</div>` : ''}
        ${projectReadOnly() ? '' : btn('openCutIn', '⚡ 已有项目切入与接手', '', 'plain mini')}</section>
      <section><div class="row"><h3>关联参考设计库</h3><small id="profileRefCount"></small></div>
        <div class="pmic-profile-refs">${refs.map((r) => `<label class="check">
          <input type="checkbox" name="referenceLibIds" value="${h(r.id)}" data-code="${h(r.pdkCode)}" ${attached.includes(r.id) ? 'checked' : ''}>
          <span>${h([r.name || r.lib, r.pdkCode, r.archived && '已归档'].filter(Boolean).join(' · '))}
            <span class="chip warn" hidden>跨工艺参考</span></span></label>`).join('') || '<small>还没有登记参考库</small>'}</div>
        ${btn('profileRegister', '＋ 登记参考设计库', 'ref', 'plain mini')}</section>
      </div><div id="profilePlan" role="status" class="stack compact" hidden></div>
      ${writable ? '' : note('请由有知识审批权限的工程师确认应用变更。')}`;
    let preview, previewSeq = 0;
    const form = modal('项目档案', body, writable ? '确认应用' : '', async () => {
      if (!preview || preview.key !== JSON.stringify(selection()) || preview.version !== revision())
        throw Error('档案或卡片已变化，请重新预览。');
      if (!profileWritable()) throw Error(readOnlyHint);
      const current = guardUI();
      const result = await mutation({ action: 'applyProjectProfile', ...preview.selection }, preview.rid);
      if (!current()) return;
      if (result.projectProfile) state.projectProfile = result.projectProfile;
      if (result.cadenceWatch) state.cadenceWatch = result.cadenceWatch;
      delete form.dataset.unsaved;
      close();
      const saved = await refresh(result.projectId, true, true);
      if (project() === result.projectId) toast(saved ? '已应用项目档案，关联卡片已同步。' : '项目档案已保存，请刷新核对。');
    }, true);
    const plan = $('profilePlan'), confirm = $('confirmAction'), boxes = [...form.querySelectorAll('[name=referenceLibIds]')];
    const selection = () => ({ targetPdkId: form.elements.targetPdkId.value,
      referenceLibIds: boxes.filter((el) => el.checked).map((el) => el.value) });
    const revision = () => JSON.stringify([state.version, state.projectProfile?.profileRev, state.projectProfile?.targetPdk?.rev,
      ...['pdk', 'ref'].map((type) => registryEntries(type).map((e) => [e.id, e.rev, e.archived]))]);
    function update() {
      previewSeq++;
      preview = null;
      if (confirm) confirm.disabled = true;
      plan.hidden = true;
      const { targetPdkId, referenceLibIds } = selection();
      const code = pdks.find((p) => p.id === targetPdkId)?.code;
      for (const el of boxes) {
        el.disabled = !el.checked && referenceLibIds.length >= 4;
        el.closest('label').querySelector('.chip').hidden = !code || !el.dataset.code || el.dataset.code === code;
      }
      $('profileRefCount').textContent = referenceLibIds.length + ' / 4';
      $('panelError').textContent = '';
    }
    form.previewProfile = async () => {
      const current = guardUI(), seq = ++previewSeq, version = revision(), fields = selection();
      if (confirm) confirm.disabled = true;
      plan.hidden = true;
      preview = null;
      $('panelError').textContent = '';
      const result = await post({ action: 'previewProjectProfile', projectId: project(), ...fields });
      if (!current() || seq !== previewSeq || result.projectId !== project()) return;
      if (version !== revision()) throw Error('预览期间档案或卡片已变化，请重新预览。');
      plan.innerHTML = profilePlan(result);
      plan.hidden = false;
      preview = { key: JSON.stringify(fields), selection: fields, version, rid: uid() };
      if (confirm) confirm.disabled = false;
      plan.scrollIntoView({ block: 'nearest' });
    };
    form.registerProfile = (type) => {
      const fields = selection();
      openRegistryEditor(type, {}, (entry) => {
        if (type === 'pdk' && entry?.id) fields.targetPdkId = entry.id;
        if (type === 'ref' && entry?.id && fields.referenceLibIds.length < 4) fields.referenceLibIds.push(entry.id);
        openProjectProfile(fields);
      });
    };
    form.addEventListener('change', update);
    update();
    if (draft) form.dataset.unsaved = '1';
    if (binding?.lib) {
      updateCadenceStatus();
      void checkCadenceUpdates(false);
    }
  }
  async function acceptObservedScan() {
    if (!pmic || !project() || !profileWritable() || state.cadenceWatch?.status !== 'changed' || cadenceBusy.has(project())) return;
    const projectId = project(), epoch = projectEpoch, form = $('profileCadenceStatus')?.closest('dialog[open] form');
    if (form?.dataset.unsaved) return tell('请先应用档案修改，或放弃修改后再同步快照。');
    if (form) form.inert = true;
    try {
      const result = await mutation({ action: 'applyProjectProfile', acceptObservedScan: true });
      if (projectEpoch !== epoch || projectId !== project() || result.projectId !== projectId) return;
      state.cadenceWatch = result.cadenceWatch;
      if (result.projectProfile) state.projectProfile = result.projectProfile;
      updateProfileChip();
      updateCadenceStatus();
      if ($('inboxRows') && !$('choiceSpot').contains(document.activeElement)) renderInbox();
      const synced = await refresh(projectId, true, true);
      if (epoch === projectEpoch) toast(synced ? '已同步 Cadence 快照。' : '快照已同步，请刷新核对。');
    } finally {
      if (form) form.inert = false;
    }
  }
  function updatePolledHtml(el, html) {
    if (!pmic || el._awSig !== html) {
      el.innerHTML = html;
      if (pmic) el._awSig = html;
    }
  }
  function bar() {
    const p = state.project;
    syncProjectPicker();
    $('export').hidden = !p;
    const model = state.enabled ? state.model : '知识可用 · 模型未启用';
    if (pmic) {
      const chip = $('modelChip');
      chip.hidden = false;
      if (chip.title !== model || !chip.childElementCount) {
        chip.title = model;
        const display = pmicModelText(model || '模型未启用');
        chip.setAttribute('aria-label', '设置模型 · ' + display);
        const parts = display.split(' · ');
        const name = parts.splice(0, parts.length > 2 ? 2 : 1).join(' · ');
        chip.innerHTML = `<b>${h(name)}</b><span>${h(parts.join(' · ') || '配置模型与岗位')}</span>`;
      }
    } else $('model').textContent = model;
    $('routing').title = '设置 · 主题与模型路由' + (state.model ? ' · ' + state.model : '');
    if (!pmic || !viewedMaterial) updatePolledHtml($('breadcrumb'),
      `<b title="${h(p?.name)}">${h(p?.name || '本机工作区')}</b>` +
      (page === 'home' ? '' : `<span>/</span><span>${h(names[page])}</span>`));
    $('goalWrap').hidden = !p;
    const archLabel = pmic ? ' · 架构 ' + archVersion() : '';
    $('goalChip').textContent = '目标 R' + (p?.rev || 1) + archLabel;
    $('goalChip').setAttribute('aria-label', (canEditGoal() ? '修订目标 R' : '查看共同目标 R') + (p?.rev || 1) + archLabel);
    $('goalInfo').textContent = p?.goal || '';
    if (pmic) updateProfileChip();
    if (pmic) $('teamBadge').hidden = !p;
    $('teamBadge').textContent = team.badge(state.collab);
    const connection = team.connection(state.collab);
    if (connection) {
      const detail = document.createElement('small');
      detail.textContent = connection;
      $('teamBadge').append(detail);
    }
    $('teamBadge').dataset.live = state.collab?.online ? 'yes' : 'no';
    const counts = {
      home: inboxItems().length,
      team: team.pendingCount(state.collab),
      ...(pmic ? {
        specs: state.cards.filter(isSpecBaselineCard).length,
        flow: activeRuns().length,
        arch: state.architectures?.length ? 'V' + h(state.architectures[0].rev) : 0,
        memory: state.cards.filter(isKnowledgeBaseCard).length,
      } : { memory: state.cards.length }),
      review: reviewData.items.filter((v) => v.state === 'proposed').length,
      runs: state.runs.length,
      archive: state.archiveStats?.archiveCount || 0,
    };
    const selectedPage = pmic && viewedMaterial ? 'review' : page;
    updatePolledHtml($('nav'), Object.entries(names).filter(([id]) => !pmic || id !== 'team' || !!state.collab?.enabled).map(([id, label]) =>
      `<button type="button" data-do="nav" data-key="${id}" ${pmic && id === 'arch' ? 'title="项目架构 · 芯片模块与信号流框图"' : ''} ${id === selectedPage ? 'aria-current="page"' : ''}>
      ${icon(id)}${label}${counts[id] || (pmic && (['specs', 'memory'].includes(id) || (id === 'flow' && !state.runs.length))) ? '<span class="sideCount">' + counts[id] + '</span>' : ''}</button>`,
    ).join(''));
    if (pmic) {
      $('knowledgeFunnel').hidden = true;
      $('runCount').closest('.side-section').hidden = true;
      document.querySelector('.bottom-tools [data-key="runs"]').hidden = true;
      if (viewedMaterial) reviewBreadcrumb(viewedMaterial);
    } else {
      renderFunnel();
      renderRoles();
    }
    teamSidebar(state.collab);
  }
  const docTypes = '.docx,.pdf,.xlsx,.csv,.md,.txt,.json';
  const docNotice = pmic
    ? '<small class="muted doc-notice">本机提取核心规格页并定位页码。启用模型时，由 AI 提炼不可越过的硬边界规则、核心电气规格与待拍板项（均附 [p.页码] 供本地复核）。</small>'
    : '<small class="muted doc-notice">本机提取文档。启用模型时，会将提取的草稿交给模型标注优先核对项。</small>';
  const specKinds = { rule: '硬边界规则', target: '项目规格指标', question: '立项待拍板', note: '规格备注' };
  const specEditorKinds = { rule: '硬边界与限制规则', target: '项目规格指标', question: '立项待拍板疑问' };
  const knowledgeKinds = {
    lesson: '设计经验', counterexample: '失效反例', rule: '电路 / 版图设计准则',
    decision: '架构与设计决定', evidence: '仿真与实测证据', note: '设计随手记',
  };
  const docSelections = new WeakMap();
  // Only pending PMIC project uploads allow submitting before the preview is ready.
  const docIngestTasks = new WeakMap();
  const attachedUploads = new Set();
  const activeBgImports = new Map();
  function readFileBase64(file, signal) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      const abort = () => reader.abort();
      signal?.addEventListener('abort', abort, { once: true });
      reader.onloadend = () => signal?.removeEventListener('abort', abort);
      reader.onerror = reader.onabort = () => reject(Error('无法读取文档，请检查文件后重试。'));
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.readAsDataURL(file);
    });
  }
  function docUpload(target, label) {
    return `<label class="doc-upload-btn" tabindex="0">📄 ${h(label)}
      <input type="file" data-doc-upload="${target}" accept="${docTypes}" hidden></label>${docNotice}`;
  }
  const docPreview = '<div class="doc-ingest-preview" role="status"></div>';
  function verifyList(title, notes) {
    return notes?.length ? `<div class="hint attn doc-notes"><b>${h(title)}</b>
      <ul>${notes.map((s) => '<li>' + h(s) + '</li>').join('')}</ul></div>` : '';
  }
  function docReport(res, pick = true) {
    const cards = res.candidateCards || [];
    const ai = res.source === 'ai';
    const aiLabel = pmic ? 'AI 规格与边界提炼' : 'AI 保守整理';
    const counts = pmic
      ? `硬边界规则 ${res.constraints?.length || 0} · 核心电气规格 ${res.metrics?.length || 0}${res.deliverables?.length ? ' · 交付项 ' + res.deliverables.length : ''}`
      : `指标 ${res.metrics?.length || 0} · 交付项 ${res.deliverables?.length || 0} · 约束 ${res.constraints?.length || 0}`;
    const engine = pmic && ai && res.engine ? `<small class="muted">${h(res.engine)}</small>` : '';
    const report = `<div class="cardline">${tag(ai ? aiLabel : '本机保守核对规则', 'info')}${engine}
      <strong>${h(res.fileName)}</strong>${h(counts)}</div>
      ${pmic && !ai && res.aiFallbackReason ? note(res.aiFallbackReason, true) : ''}
      ${verifyList('待人工核对项', res.checkNotes)}`;
    if (!pick) return report;
    if (!cards.length) return report + note(pmic ? '未提炼出可导入的规格或边界条目，请核对原文与文档格式。' : '没有可导入的待核卡，请核对原文与文档格式。');
    const heading = pmic ? '勾选存入本项目「目标与规格」（供电路设计与仿真验收作硬判据）' : '勾选要保存的待核卡';
    const role = (c) => pmic ? `[待核·${h(specKinds[c.kind] || kinds[c.kind] || c.kind)}]` : `[待核] ${h(kinds[c.kind] || c.kind)}`;
    return report + `<b>${heading} · ${cards.length} 条</b><div class="doc-candidates">${cards.map((c, i) =>
      `<label class="check"><input type="checkbox" name="ingestCard" value="${i}" checked>
        <span>${role(c)} · ${h(c.title)}${c.loc || c.source ? '（' + h(c.loc || c.source) + '）' : ''}
          ${c.body && c.body !== c.title ? '<small class="doc-card-detail">' + h(c.body) + '</small>' : ''}</span></label>`
    ).join('')}</div>`;
  }
  function fillDocField(input, value) {
    input.value = value || '';
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }
  function fillProjectGoal(input, draft) {
    const original = input.value, limit = input.maxLength;
    if (original.trim()) {
      if (original.includes(draft)) return;
      const combined = original + '\n\n' + draft;
      if (combined.length <= limit) {
        const caret = document.activeElement === input && [input.selectionStart, input.selectionEnd, input.selectionDirection];
        fillDocField(input, combined);
        if (caret) input.setSelectionRange(...caret);
        return;
      }
      if (!confirm('当前目标已有填写内容，是否用文档整理草稿替换？')) return;
    }
    fillDocField(input, short(draft, limit, limit, ''));
  }
  function showDocProgress(preview, target, fileName) {
    const started = Date.now();
    const useAi = (state.ingestReady ?? state.enabled) && Boolean(state.ingestModel || state.ingestReady === undefined);
    const ingestModel = state.ingestModel || state.model || '已启用模型';
    preview.innerHTML = `<div class="doc-ingest-live">
      <div class="doc-progress-text"></div>
      <div class="doc-progress-bar" role="progressbar" aria-label="正在提炼文档"></div>
      <div class="doc-progress-actions">
        ${target === 'project' ? '<small class="muted">可先填写项目名称，或直接点右下角「立即创建项目（后台自动导入规格）」无需在此等待。</small>' : ''}
        ${target === 'cards' ? '<button type="button" class="secondary mini" data-doc-bg="cards">后台自动提炼并导入</button>' : ''}
        <button type="button" class="ghost mini" data-doc-cancel>取消等待</button>
      </div></div>`;
    const label = preview.querySelector('.doc-progress-text');
    function update() {
      const sec = Math.floor((Date.now() - started) / 1000);
      label.textContent = sec < 2
        ? `第 1/2 步 · 正在本机清洗《${fileName}》页眉页脚并定位核心规格章节…`
        : useAi
          ? `第 2/2 步 · 正在调用 ${pmic ? pmicModelText(ingestModel) : ingestModel} 提炼硬边界与电气规格（已用时 ${sec}s，通常 15~25 秒）…`
          : `第 2/2 步 · 正在按本机规则提取文档规格与边界草稿（已用时 ${sec}s）…`;
    }
    update();
    return setInterval(update, 1000);
  }
  function initDocUpload(form, applyPlan) {
    const input = form.querySelector('[data-doc-upload], #planDocInput');
    const target = applyPlan ? 'task_spec' : input.dataset.docUpload;
    const mode = applyPlan ? 'task_spec' : target === 'cards' ? 'cards_only' : 'project_spec';
    const preview = form.querySelector(applyPlan ? '#planSummary' : '.doc-ingest-preview');
    const submit = form.querySelector('[type=submit]'), planButton = form.querySelector('#draftPlanBtn');
    const fields = form.elements;
    const instant = pmic && target === 'project';
    if (instant) fields.name.addEventListener('input', () => { delete fields.name.dataset.autoStem; });
    if (fields.goal) countField(fields.goal, false);
    preview.addEventListener('change', () => { delete form.dataset.cardsRid; });
    input.onchange = async () => {
      const file = input.files[0];
      input.value = '';
      if (!file || !boundToProject(form) || form.dataset.busy || form.dataset.ingesting) return;
      if (planButton?.disabled || submit.disabled) return toast('请等当前操作完成后再上传文档。');
      const existingGoal = target === 'goal' ? fields.goal.value : '';
      const wasUnsaved = form.dataset.unsaved;
      const projectId = instant ? '' : project();
      // A new project has no ID yet for the backend to look up its local-only policy.
      const targetPdk = instant && activePdkProfiles().find((p) => p.id === fields.targetPdkId?.value);
      const current = () => boundToProject(form) && (form.id !== 'panelForm' || $('panel').open);
      const stem = file.name.replace(/\.[^.]+$/, '').trim();
      const controller = new AbortController();
      const task = { fileName: file.name, stem, target, controller, detached: false, finish, cancel };
      attachedUploads.add(task);
      const origSubmitText = submit.textContent;
      let edited = false;
      const markEdit = (e) => {
        // flow is a radio group, so fields.flow is a RadioNodeList.
        if (!applyPlan || ['task', 'accept', 'flow', 'tags'].includes(e.target.name)) edited = true;
      };
      if (!pmic || applyPlan) form.addEventListener('input', markEdit);
      if (applyPlan) form.addEventListener('change', markEdit);
      form.dataset.ingesting = '1';
      if (form.id === 'panelForm') $('panelError').textContent = '';
      input.disabled = true;
      submit.disabled = !instant;
      if (instant) {
        if ((!fields.name.value.trim() || fields.name.dataset.autoStem === '1') && stem) {
          fillDocField(fields.name, short(stem, 80, 80, ''));
          fields.name.dataset.autoStem = '1';
        }
        // Native validation precedes submit. addProject supplies both missing values.
        fields.name.required = fields.goal.required = false;
        submit.textContent = '立即创建项目（后台自动导入规格）';
        docIngestTasks.set(form, task);
      }
      if (planButton) planButton.disabled = true;
      const previous = [...preview.childNodes].filter((node) => !node.matches?.('[data-doc-error]'));
      function restorePreview(message) {
        preview.innerHTML = `<div class="hint attn" data-doc-error>${h(message)}${previous.length ? ' 已保留上次整理结果。' : ''}</div>`;
        preview.append(...previous);
      }
      function finish() {
        // Cancel and detach release the UI synchronously, before a late fetch can settle.
        if (task.finished) return;
        task.finished = true;
        attachedUploads.delete(task);
        clearInterval(task.timer);
        form.removeEventListener('input', markEdit);
        form.removeEventListener('change', markEdit);
        if (task.detached) preview.replaceChildren();
        if (instant) {
          docIngestTasks.delete(form);
          fields.name.required = fields.goal.required = true;
          submit.textContent = origSubmitText;
        }
        delete form.dataset.ingesting;
        input.disabled = false;
        submit.disabled = !!form.dataset.busy;
        if (planButton) {
          planButton.disabled = false;
          planButton.textContent = planButtonLabel(fields.task.value);
        }
      }
      function resetAutoStem() {
        if (!instant) return;
        if (fields.name.dataset.autoStem === '1') {
          fields.name.value = '';
          fields.name.dispatchEvent(new Event('input'));
          delete fields.name.dataset.autoStem;
        }
        if (!wasUnsaved && !fields.name.value.trim() && !fields.goal.value.trim()) delete form.dataset.unsaved;
      }
      function cancel() {
        if (task.finished || (task.detached && !stopped)) return;
        controller.abort();
        resetAutoStem();
        if (!stopped) restorePreview('已取消本次文档提炼，你填写的内容已保留。');
        finish();
      }
      if (pmic) {
        task.timer = showDocProgress(preview, target, file.name);
        preview.querySelector('[data-doc-cancel]').onclick = cancel;
        if (target === 'cards') preview.querySelector('[data-doc-bg]').onclick = () => {
          if (!current() || task.finished) return;
          const targetPid = project();
          task.detached = true;
          finish();
          close();
          toast('已转入后台提炼《' + file.name + '》，完成后将自动存入「目标与规格」…');
          void importInBackground(task, targetPid, '', state.project.name);
        };
      } else preview.textContent = '正在按保守核对策略解析文档指标与交付需求…';
      async function ingest() {
        if (file.size > 8 * 1024 * 1024) throw Error('文档超过 8 MiB 上限，请拆分或导出精简指标文档。');
        const contentBase64 = await readFileBase64(file, controller.signal);
        if (!task.detached && !current()) return;
        const signal = controller.signal;
        signal.throwIfAborted();
        const payload = { action: 'ingestDocument', projectId, fileName: file.name, contentBase64, mode, existingGoal };
        if (targetPdk) {
          payload.pdkCode = targetPdk.code;
          if (targetPdk.visibility === 'local_only') payload.offlineOnly = true;
        }
        return task.detached ? bgPost(payload, signal) : post(payload, signal, { detachSession: () => task.detached });
      }
      task.promise = ingest();
      try {
        // Creation and extraction can finish in either order. A failed creation returns the result to this form.
        const { res, error } = await task.promise.then(res => ({ res }), error => ({ error }));
        if (task.creating) await task.creating;
        if (task.finished || task.detached || !current()) return;
        if (error) throw error;
        if (edited) throw Error('整理期间输入有改动，已保留你的修改。请重新上传文档。');
        if (applyPlan) return applyPlan(res);
        if (target === 'project' && res.suggestedProjectName &&
            (!fields.name.value.trim() || fields.name.dataset.autoStem === '1')) {
          fillDocField(fields.name, short(res.suggestedProjectName, 80, 80, ''));
          delete fields.name.dataset.autoStem;
        }
        if (fields.goal && res.goalDraft) {
          if (target === 'project') fillProjectGoal(fields.goal, res.goalDraft);
          else if (pmic && fields.goal.value !== existingGoal) {
            // Revised-goal drafts already include the text sent at upload time.
            const prefix = existingGoal.trim();
            const extra = res.goalDraft.startsWith(prefix) ? res.goalDraft.slice(prefix.length).trim() : res.goalDraft;
            if (extra) fillProjectGoal(fields.goal, extra);
          } else fillDocField(fields.goal, res.goalDraft);
        }
        if (target === 'goal' && !fields.reason.value.trim())
          fillDocField(fields.reason, '导入文档《' + res.fileName + '》核对更新目标');
        form.dataset.unsaved = '1';
        delete form.dataset.cardsRid;
        docSelections.set(form, res.candidateCards || []);
        preview.innerHTML = docReport(res);
      } catch (e) {
        if (task.finished || task.detached || !current()) return;
        if (!previous.length) resetAutoStem();
        restorePreview(e.name === 'TimeoutError' ? '整理文档超时，原有输入已保留。' : e.message);
      } finally {
        finish();
      }
    };
  }
  const baselineMarkers = new Set(['规格基线', '文档导入']);
  const baselineTags = (tags = []) => ['规格基线', ...tags.filter((t) => t && t !== '规格基线')].slice(0, 24);
  const reusableTags = (tags = []) => tags.filter((t) => t && !baselineMarkers.has(t));
  function docBatch(projectId, cards, requestId) {
    const drafts = cards.map((c) => ({ ...c, ...(pmic ? { tags: baselineTags(c.tags) } : {}), state: 'draft' }));
    return { action: 'batchCaptureDrafts', projectId, cards: drafts, requestId, ...(pmic ? { origin: 'worker' } : {}) };
  }
  function captureDocCards(projectId, cards, requestId = uid()) {
    return post(docBatch(projectId, cards, requestId));
  }
  function clearDocWarnings(pid) {
    for (const notice of document.querySelectorAll('.doc-bg-status.attn'))
      if (notice.dataset.projectId === pid) notice.remove();
  }
  async function importInBackground(task, pid, placeholderGoal = '', projectName = '', initialGoal = '') {
    if (stopped) return;
    const job = { pid, projectName, fileName: task.fileName, target: task.target,
      goalRid: uid(), batchRids: [], controller: task.controller };
    task.jobId = uid();
    activeBgImports.set(task.jobId, job);
    const signal = job.controller.signal;
    const readProject = () => api({ read: 'state', project: pid }, null, false, signal, { detachSession: true });
    const label = projectName ? '「' + projectName + '」' : '当前项目';
    const notice = document.createElement('div');
    notice.className = 'doc-bg-status';
    notice.dataset.projectId = pid;
    notice.setAttribute('role', 'status');
    notice.textContent = '后台正在为' + label + '提炼《' + task.fileName + '》，请保持工作台窗口开启…';
    $('content').before(notice);
    let updatedGoal = false, imported = 0, goalWarning = '';
    function warn(message) {
      toast(message, true);
      notice.classList.add('attn');
      notice.setAttribute('role', 'alert');
      const repair = placeholderGoal && !updatedGoal;
      const hint = repair ? '请核对项目目标，手动替换仍待提炼的占位内容。' : '请核对已导入条目。';
      notice.innerHTML = '<span>' + h(label + message + ' ' + hint) + '</span>' +
        (repair ? btn('repairDocGoal', '修订项目目标', pid, 'secondary mini') :
          btn('openDocSpecs', '前往目标与规格', pid, 'secondary mini')) +
        btn('dismissDocWarning', '×', '', 'plain', 'aria-label="关闭导入提醒"');
    }
    async function updateInitialGoal(res, fileName) {
      if (!placeholderGoal && !(task.target === 'project' && initialGoal && res.goalDraft?.trim())) return;
      const latest = await readProject();
      if (latest.project?.id !== pid) throw Error('未找到原项目，请核对项目列表。');
      if (latest.project.rev !== 1 || latest.project.goal !== (placeholderGoal || initialGoal)) {
        placeholderGoal = '';
        return;
      }
      if (!res.goalDraft?.trim()) throw Error('未提取到目标草稿，请核对原件。');
      const mergedGoal = placeholderGoal ? short(res.goalDraft.trim(), 12000, 12000, '') :
        (initialGoal.trim() + '\n\n' + res.goalDraft.trim()).trim();
      if (!placeholderGoal && (mergedGoal.length > 12000 || mergedGoal === initialGoal.trim())) return;
      // Drafts must bind to the completed goal revision. Never overwrite an engineer's edit.
      try {
        await bgPost({ action: 'goal', projectId: pid, rev: 1, goal: mergedGoal,
          reason: '完成《' + fileName + '》规格与硬边界自动提炼', requestId: job.goalRid }, signal);
        updatedGoal = true;
      } catch (e) {
        if (e.status !== 409) throw e;
        const changed = await readProject();
        if (changed.project?.id !== pid || changed.project.rev <= 1) throw e;
        placeholderGoal = '';
      }
    }
    try {
      const res = await task.promise;
      if (stopped || signal.aborted) return;
      const cards = res.candidateCards || [];
      const fileName = res.fileName || task.fileName;
      // A parameter table can yield useful cards without a usable project goal.
      try {
        await updateInitialGoal(res, fileName);
      } catch (e) {
        if (stopped || signal.aborted) return;
        goalWarning = '项目目标未能自动更新。' + (e.message || '请核对原件。');
      }
      for (let i = 0; i < cards.length; i += 24) {
        const idx = i / 24, chunk = cards.slice(i, i + 24);
        await bgPost(docBatch(pid, chunk, job.batchRids[idx] ||= uid()), signal);
        imported += chunk.length;
      }
      // Only the display update may wait for a foreground project switch.
      if ($('shell').inert || renderedEpoch !== projectEpoch) await activeRefresh;
      if (!signal.aborted && !offline && project() === pid && renderedEpoch === projectEpoch) await refresh(pid, true, true);
      if (stopped || signal.aborted) return;
      const reason = res.source !== 'ai' && res.aiFallbackReason;
      const summary = cards.length ? '已存入 ' + cards.length + ' 条待核规格与硬边界' :
        updatedGoal ? '未提取到结构化规格卡，已更新目标草稿，请核对原件' : '未提取到结构化规格卡，请核对原件';
      const notes = res.checkNotes?.length ? '（含 ' + res.checkNotes.length + ' 条核对提示）' : '';
      if (goalWarning) return warn('《' + fileName + '》' + summary + notes + '。' + goalWarning);
      toast('《' + short(fileName, 22) + '》' + summary + notes + '。' + (reason ? ' ' + reason : ''), !!reason);
    } catch (e) {
      if (stopped || signal.aborted) return;
      warn('《' + task.fileName + '》后台提炼未完成。' + goalWarning +
        (imported ? '已存入 ' + imported + ' 条，请核对后补导。' : '') + (e.message || '请在「目标与规格」重试'));
    } finally {
      activeBgImports.delete(task.jobId);
      if (!notice.classList.contains('attn')) notice.remove();
    }
  }
  async function savePickedCards(fd, form, pid, saved = '', committed = Boolean(saved)) {
    const candidates = docSelections.get(form) || [];
    const picked = fd.getAll('ingestCard').map((i) => candidates[i]).filter(Boolean);
    if (!picked.length) {
      if (committed) return '';
      throw Error(pmic ? '请先上传规格书，并勾选至少一条规格或边界条目。' : '请先上传文档，并勾选至少一条待核卡。');
    }
    try {
      await captureDocCards(pid, picked, (form.dataset.cardsRid ||= uid()));
      return '';
    } catch (e) {
      if (!committed) throw e;
      return saved + (pmic ? '，请在「目标与规格」补导待核条目。' : '，部分待核指标卡需在知识库补导：') + e.message;
    }
  }
  function importDocCards() {
    const form = modal(pmic ? '从规格书 / Datasheet 提炼规格与硬边界' : '从文档导入待核指标',
      docUpload('cards', pmic ? '上传 Datasheet / 规格书（PDF / Word / XLSX / CSV / MD）' : '上传 Word / PDF / XLSX / CSV / MD / TXT / JSON 文档') +
      (pmic ? '<div class="buttonbar">' + btn('openExternalLibrary', '📁 选整个资料文件夹批量识别…', 'specs', 'secondary mini') + '</div>' : '') +
      note(pmic ? '核对原文页码、单位和工况后再勾选。勾选项将作为本项目待核规格与硬边界基线保存。' : '核对文档来源、单位和工况后再勾选。导入的卡片仅作待核草稿。') + docPreview,
      pmic ? '存入本项目规格与边界基线' : '导入为待核知识卡', async (fd, f) => {
        await savePickedCards(fd, f, project());
        if (!boundToProject(f)) return;
        close();
        if (pmic) {
          resetSpecFilters();
          page = 'specs';
        }
        await refresh(project(), true);
        toast(pmic ? '已存入本项目「目标与规格」，请核对工况后再转现行。' : '已导入本项目待核知识卡，请核对后再转现行。');
      }, true);
    initDocUpload(form);
  }
  function newProjectForm() {
    const pdks = pmic ? activePdkProfiles() : [];
    return `${docUpload('project', pmic ? '上传规格书 / Datasheet 自动提炼硬边界与指标' : '上传 Word / PDF 指标与交付需求自动整理')}
      ${field('项目名称', 'name', '', 80, '例如 电源管理平台', 0, true)}
      ${field('长期目标与不可越过的边界', 'goal', '', 12000, '希望最终交付什么？哪几条约束不能改变？', 3, true)}
      ${docPreview}${pdks.length ? `<details class="pmic-project-pdk"><summary>目标工艺库（可选）</summary>
        ${targetPdkSelect(pdks)}<small class="muted">如需仅本机提炼，请先选择仅本机工艺，再上传规格书。</small></details>` : ''}
      <fieldset class="team-domains project-type"><legend>项目类型</legend>
        <label class="check"><input name="projectType" type="radio" value="personal" checked>个人项目</label>
        <label class="check"><input name="projectType" type="radio" value="team">团队项目</label>
      </fieldset>
      <small class="muted">个人项目可随时邀请同事。选择团队项目，创建后将直接设置主机和职责域。</small>`;
  }
  const pendingGoalStart = '正在从《', pendingGoalEnd = '》后台提炼长期目标、硬边界与电气规格基线（待核对）…';
  function isPlaceholderGoal(goal) {
    return !goal?.trim() || (goal.startsWith(pendingGoalStart) && goal.endsWith(pendingGoalEnd));
  }
  async function addProject(fd, form) {
    const current = guardUI();
    const pending = docIngestTasks.get(form);
    let placeholderGoal = '';
    if (pending) {
      const fields = form.elements;
      if (!fields.name.value.trim()) {
        const name = short(pending.stem, 80, 80, '');
        if (!name) throw Error('请填写项目名称。');
        fillDocField(fields.name, name);
        fd.set('name', name);
      }
      if (!fields.goal.value.trim()) {
        placeholderGoal = pendingGoalStart + pending.fileName + pendingGoalEnd;
        fillDocField(fields.goal, placeholderGoal);
        fd.set('goal', placeholderGoal);
      }
      pending.detached = true;
      delete form.dataset.ingesting;
    }
    const projectName = String(fd.get('name') || '').trim();
    const initialGoal = placeholderGoal ? '' : String(fd.get('goal') || '').trim();
    let result;
    try {
      const creation = post({
        action: 'project',
        name: projectName,
        goal: fd.get('goal'),
        ...(pmic && fd.get('targetPdkId') ? { targetPdkId: fd.get('targetPdkId') } : {}),
        requestId: (form.dataset.rid ||= uid()),
      });
      if (pending) pending.creating = creation.catch(() => {});
      result = await creation;
    } catch (e) {
      if (pending) {
        pending.detached = false;
        form.dataset.ingesting = '1';
        if (placeholderGoal && form.elements.goal.value === placeholderGoal) fillDocField(form.elements.goal, '');
      }
      throw e;
    }
    // The write is committed, even if the following state or reviews read fails.
    delete form.dataset.unsaved;
    delete form.dataset.rid;
    if (form.id === 'firstProject') {
      form.elements.name.value = '';
      form.elements.goal.value = '';
      delete form.elements.name.dataset.autoStem;
      form.elements.name.dispatchEvent(new Event('input'));
      form.elements.goal.dispatchEvent(new Event('input'));
      form.querySelector('.doc-ingest-preview')?.replaceChildren();
    }
    pending?.finish();
    if (pending) void importInBackground(pending, result.id, placeholderGoal, projectName, initialGoal);
    const warning = !pending && current() ? await savePickedCards(fd, form, result.id, '项目已建立') : '';
    const landed = current() && await refresh(result.id, true);
    if (!landed) return;
    const isTeam = fd.get('projectType') === 'team';
    const importing = pending && activeBgImports.has(pending.jobId);
    const preserveToast = pending && !importing && (
      (!$('toast').hidden && $('toast').dataset.error === 'true') ||
      [...document.querySelectorAll('.doc-bg-status.attn')].some((el) => el.dataset.projectId === result.id));
    const waitForGoal = isTeam && placeholderGoal && (importing || state.project.goal === placeholderGoal);
    if (isTeam || pending) nav(isTeam && !waitForGoal ? 'team' : 'specs', { preserveToast });
    if (waitForGoal) {
      if (importing) toast('项目已建立，待后台规格目标提炼完成（或手动确认项目目标）后即可开启团队房间。');
      return;
    }
    if (importing) toast('项目已建立，后台正在从《' + pending.fileName + '》提炼硬边界与电气规格…');
    else if (warning) toast(warning, true);
    else if (!isTeam && !pending) toast('项目已建立，可先记一条判断。');
    if (!isTeam) return;
    try { await team.action('teamHost'); }
    catch (e) { if (project() === result.id && !stopped) tell('项目已建立。' + e.message); }
  }
  function newProject() {
    const form = modal(
      '建立知识项目',
      (pmic ? btn('openCutIn', '⚡ 已有项目切入与接手（直连 Cadence · 局部 / 整库 / 参考库）', 'new', 'secondary pa-cut-in') : '') +
        newProjectForm() + note('各项目分别保存。文档整理只生成草稿，需确认工作包后才会派工。'),
      '创建项目',
      addProject,
    );
    initDocUpload(form);
    form.elements.name.focus();
  }
  const simplifyGoalLabel = '✨ 一键精简为纯核心指标（去型号与包装）';
  async function simplifyGoalDraft(form) {
    if (!boundToProject(form)) return tell(projectHint);
    const btnEl = $('simplifyGoalBtn'), statusEl = $('simplifyGoalStatus'),
      goalInput = form.elements.goal, reasonInput = form.elements.reason;
    if (!btnEl || btnEl.disabled) return;
    if (!goalInput.value.trim()) {
      goalInput.focus();
      return toast('请先填写或导入项目目标。');
    }
    const pid = project(), epoch = projectEpoch, serial = modalSerial, snapshot = goalInput.value;
    let edited = false;
    const onEdit = () => { edited = true; };
    goalInput.addEventListener('input', onEdit);
    btnEl.disabled = true;
    btnEl.textContent = '正在提炼纯核心指标…';
    statusEl.className = 'muted';
    statusEl.textContent = '正在剔除参考型号版本与营销描述，提炼纯电学核心指标…';
    try {
      const res = await post({ action: 'simplifyGoal', projectId: pid, goal: snapshot });
      if (pid !== project() || epoch !== projectEpoch || serial !== modalSerial || !form.isConnected || !$('panel').open) return;
      if (edited && goalInput.value !== snapshot) {
        statusEl.className = 'amber';
        statusEl.textContent = '精简期间你已修改目标文本，已保留你的输入；如需精简请再点一次。';
        return;
      }
      if (typeof res?.goal !== 'string' || !res.goal.trim()) throw Error('未能生成精简目标，请重试或手动删减。');
      fillDocField(goalInput, res.goal.trim());
      if (reasonInput && !reasonInput.value.trim())
        fillDocField(reasonInput, res.reason || '精简项目目标为纯芯片核心指标，剔除参考型号版本与营销描述');
      form.dataset.unsaved = '1';
      statusEl.className = res.warning ? 'amber' : 'mint';
      statusEl.textContent = res.source === 'ai'
        ? '已提炼为纯芯片核心指标' + (res.engine ? '（' + res.engine + '）' : '') + '，请核对数值后点「保存新目标」。'
        : (res.warning || '已按本机规则精简，请核对数值后点「保存新目标」。');
    } catch (e) {
      if (form.isConnected && serial === modalSerial) {
        statusEl.className = 'amber';
        statusEl.textContent = e.message || '精简未完成，可重试或直接手动编辑。';
      }
    } finally {
      goalInput.removeEventListener('input', onEdit);
      if (btnEl.isConnected) {
        btnEl.disabled = false;
        btnEl.textContent = simplifyGoalLabel;
      }
    }
  }
  function goalEdit({ autoSimplify = false } = {}) {
    if (!canEditGoal()) return modal('共同目标 · R' + state.project.rev,
      '<p class="wrap">' + h(state.project.goal) + '</p>' + note('由主机或架构负责人修订目标。'));
    const p = state.project;
    const hist = state.projectHistory || [];
    const simplifyBar = pmic ? `<div class="row goal-simplify-bar">
      ${btn('runSimplifyGoal', simplifyGoalLabel, '', 'secondary mini', 'id="simplifyGoalBtn"')}
      <small id="simplifyGoalStatus" class="muted" role="status"></small></div>` : '';
    const body =
      docUpload('goal', pmic ? '上传新版规格书 / Datasheet 合并硬边界与指标' : '上传新版 Word / PDF 需求文档合并整理') +
      simplifyBar +
      field('项目目标', 'goal', p.goal, 12000, '写出关键约束和目标', 5, true) +
      field('本次修改原因', 'reason', '', 1000, '改变了什么，为什么？', 2, true) +
      docPreview +
      note('目标换版后，已引用旧目标的成果需要重新核查。不会自动发起新工作。', true) +
      '<details><summary>历次目标 · ' +
      hist.length +
      '</summary>' +
      [...hist]
        .reverse()
        .map(
          (i) =>
            `<div class="note-card"><b>R${h(i.rev)}</b> · ${h(smallDate(i.at))}<p class="wrap">${h(i.goal)}</p><small>${h(i.reason)}</small></div>`,
        )
        .join('') +
      '</details>';
    const form = modal('修订项目目标 · R' + p.rev, body, '保存新目标', async (fd, f) => {
      if (state.project?.id === p.id && state.project.rev !== p.rev)
        throw Error('项目目标已在后台更新至 R' + state.project.rev + '，请先复制当前修改并重新打开「修订项目目标」核对合并。');
      const cardsOnly = String(fd.get('goal') || '').trim() === p.goal.trim() && fd.getAll('ingestCard').length > 0;
      if (!cardsOnly) {
        await mutation(
          { action: 'goal', rev: p.rev, goal: fd.get('goal'), reason: fd.get('reason') },
          (f.dataset.rid ||= uid()),
        );
        clearDocWarnings(p.id);
      }
      if (!boundToProject(f)) return;
      const saved = cardsOnly ? '项目目标保持不变，已导入所选待核条目' : '新版目标已记录';
      // If only cards are being saved, keep the editor and selection for a failed write.
      const warning = await savePickedCards(fd, f, p.id, saved, !cardsOnly);
      if (!boundToProject(f)) return;
      close();
      await refresh(p.id, true);
      toast(warning || (cardsOnly ? saved : '新版目标已记录，旧版保留。'), !!warning);
    });
    if (pmic) bindReasonPresets(form, 'reason', () => reasonPresets.goal);
    initDocUpload(form);
    form.runSimplifyGoal = () => simplifyGoalDraft(form);
    if (pmic && autoSimplify) void simplifyGoalDraft(form);
  }
  function welcome() {
    const creationNotice = pmic
      ? '内容保存在本机。直接填写并创建项目不会调用模型；上传规格书 / Datasheet 时将调用模型智能提炼硬边界与规格基线（未配置模型时回退本机提取）。'
      : '内容保存在本机。创建项目不会调用模型。';
    const archiveEntry = (state.archiveStats?.archiveCount || 0) > 0
      ? `<section class="archive-entry"><strong>${icon('archive')} 已结项知识可随时查阅</strong>
        ${btn('nav', '打开本机知识存档 · ' + state.archiveStats.archiveCount + ' 个已结项项目', 'archive', 'secondary')}</section>` : '';
    const shortcuts = pmic ? `<p class="muted welcome-divider">或从已有工程 / 团队开始</p><div class="buttonbar welcome-shortcuts">
      ${btn('openCutIn', '⚡ 已有项目切入与接手（直连 Cadence · 局部 / 整库 / 参考库）', 'new', 'secondary pa-cut-in')}
      ${btn('openTeamJoin', '🤝 加入同事团队项目（输入配对码）', '', 'secondary')}
      ${btn('openExternalLibrary', '📁 导入已有知识库 / Skill 技能库', '', 'secondary')}</div>` : '';
    return `<div class="intro">${archiveEntry}<section class="welcome panel"><div class="kicker">AW　/　${pmic ? 'PMIC辅助工作台' : '研发核心工作区'}</div><h1>从一条设计判断开始</h1><p class="introline">随时记下你的想法。让技术与研发岗位沿着同一套依据工作，交付时看图、核参数、留意见。</p><form id="firstProject">${newProjectForm()}<button class="primary" type="submit">建立项目　→</button></form><p class="subtext">${creationNotice}</p>${shortcuts}</section>
 <section class="panel stack">${pmic ? `<div class="pmic-welcome-steps">
   <div class="panel-head"><h2>芯片研发 4 步闭环</h2></div>
   <div class="workflow-row"><b>① 规格与架构定界</b><p>从规格书提取硬边界，核对输入范围、负载工况和模块接口。</p></div>
   <div class="workflow-row"><b>② 电路与版图参数推导</b><p>拆分模块指标，推导器件尺寸、匹配要求与寄生预算。</p></div>
   <div class="workflow-row"><b>③ 独立验算与反例挑战</b><p>换一条路径复算关键指标，检查工艺角、温度和负载极限。</p></div>
   <div class="workflow-row"><b>④ Virtuoso / Spectre 原件回验沉淀</b><p>对照同版图纸和波形复核结论，把适用条件与例外记入待核经验卡。</p></div>
 </div>` : `<div><div class="panel-head"><h2>三中心怎样协作</h2>${tag('流程预览')}</div>${graph(
   ['research', 'design', 'tech_challenge', 'knowledge'].map((worker) => ({ worker })),
   true,
 )}</div>
 <div><div class="workflow-row"><b>知识中心 · 留住依据</b><p>保留例外、失败原因和改版经过。让下一次工作接得上。</p></div>
 <div class="workflow-row"><b>技术与研发 · 分工执行</b><p>先选依据，再让技术预研和研发岗位按前置关系工作。</p></div>
 <div class="workflow-row"><b>工程师 · 审阅留版</b><p>核对参数、图纸和验证记录。小修覆盖候选，接收后留下关键版本。</p></div></div>`}
 ${state.hasTrial ? '<div class="lineage"><b>本机有已核对的隔离图纸</b><p>原理图、版图、端口与连接表。仅供审阅，不改动原工程。</p><div class="hero-act">' + btn('trial', '查看双视图网页 ↗', '', 'primary') + btn('trialDownload', '下载只读版') + '</div></div>' : ''}
 </section></div>`;
  }
  function quick() {
    if (projectReadOnly()) return note(readOnlyHint);
    return `<section class="quick-dock" aria-label="快速记录">
      <form id="captureForm" class="compose">
        <div class="quick-line">
          <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
            <path d="M4 16 16 4q2-2 4 0t0 4L8 20l-5 1ZM14 6l4 4M12 21h9"/>
          </svg>
          <textarea id="captureText" name="body" aria-label="快速记录" placeholder="快速记录设计想法，存为待核知识…" rows="1" maxlength="32000" required></textarea>
          <kbd>Ctrl + K</kbd>
        </div>
        <div id="captureHint" hidden></div>
        <div class="buttonbar"><span class="tiny">只写本机 · Ctrl + Enter 保存</span>
          ${btn('organize', '补充条件与来源', '', 'ghost')}<button id="saveNote" class="primary" type="submit">${quickSaveLabel()}</button></div>
      </form></section>`;
  }
  function statusCard(c) {
    return status(c.state === 'retired' ? 'retired' : c.stale ? 'stale' : c.state);
  }
  const libraries = { project: '项目知识', personal: '本人知识' };
  const cardLibrary = (c) => c?.library === 'personal' || /^M\d{3,}$/.test(c?.code || '') ? 'personal' : 'project';
  const isSpecBaselineCard = (c) => cardLibrary(c) === 'project' && (
    c.kind === 'target' || c.kind === 'question' ||
    (['rule', 'note'].includes(c.kind) && (c.tags || []).some((t) => baselineMarkers.has(t)))
  );
  const isKnowledgeBaseCard = (c) => !isSpecBaselineCard(c);
  const kindLabel = (c) => pmic ? (isSpecBaselineCard(c) ? specKinds : knowledgeKinds)[c.kind] || kinds[c.kind] : kinds[c.kind];
  const libraryBadge = (c) => tag(pmic && isSpecBaselineCard(c) ? '项目规格与边界' : libraries[cardLibrary(c)],
    cardLibrary(c) === 'personal' ? 'personal' : 'info');
  const canApproveKnowledge = () => !state.collab?.enabled ||
    (!projectReadOnly() && (team.canApproveKnowledge?.(state.collab) ?? canEditGoal()));
  const canProposeKnowledge = () => !projectReadOnly() && !canApproveKnowledge() && team.domains(state.collab).length > 0;
  function cardWritable(c) {
    if (cardLibrary(c) === 'personal' || !state.collab?.enabled) return true;
    if (projectReadOnly()) return false;
    if (!c.shared && !c.peerReadOnly) return true;
    if (!canApproveKnowledge()) return false;
    // Pre-proposal rooms still enforce domain ownership on shared cards after a seat transfer.
    if (!c.library && !state.collab.cardProposals)
      return !c.peerReadOnly && (!c.domain || team.domains(state.collab).includes(c.domain));
    return true;
  }
  const promoteButton = (c) => cardLibrary(c) === 'personal' && c.state !== 'retired'
    ? btn('promoteCard', '转入项目知识 →', c.id, 'mini secondary') : '';
  const allowsPersonalCopy = (c) => !pmic || (!isRefInventoryCard(c) && !['target', 'question'].includes(c.kind));
  const canAbsorb = (c) => cardLibrary(c) === 'project' && c.state !== 'retired' && allowsPersonalCopy(c);
  const absorbButton = (c, highlight = false) => canAbsorb(c)
    ? btn('absorbCard', highlight ? '← 转入本人知识' : '← 吸收到本人知识', c.id, 'mini secondary') : '';
  const lineageButton = (c) => pmic && c.state !== 'retired'
    ? btn('source', '依据与变更影响', c.id, 'mini ghost') : '';
  function tile(c) {
    const pill = pmic ? cardLibrary(c) === 'project' && c.pinned && !c.stale : c.pinned || c.kind === 'rule';
    return `<article class="tile ${c.stale ? 'stale' : ''}" data-card="${h(c.id)}" data-library="${h(cardLibrary(c))}"><div class="row"><div class="cardline"><span class="mono">${h(c.code)} · R${h(c.rev)}</span>${libraryBadge(c)}${tag(kindLabel(c))}${c.reviewId ? tag('工程师审阅', 'info') : c.origin === 'worker' ? tag('AI 整理', 'info') : ''}${pill && c.state === 'active' ? tag(pmic ? '项目固定' : '常驻', 'ok') : ''}</div>${statusCard(c)}</div>
 ${team.cardFlag(c)}
 ${titleLink('card', c.title, c.id, 'tile')}
 ${c.title !== c.excerpt ? clamp(c.excerpt, 'excerpt:' + c.id + ':' + c.rev, 3, 'p', 'excerpt') : ''}
 ${c.scope ? '<div class="muted tight">适用　' + h(short(c.scope, 96)) + '</div>' : ''}
 <div class="tail">${h(smallDate(c.at))}${c.tags
   .slice(0, 4)
   .map((v) => tag(v))
   .join(
     '',
   )}${absorbButton(c)}${promoteButton(c)}${btn('card', pmic ? '详情与版本' : '查看依据与影响', c.id, 'mini ghost')}${lineageButton(c)}${cardWritable(c) && c.state !== 'retired' && (c.stale || c.state === 'draft') ? btn('edit', c.stale ? '重验修订' : '核对', c.id, 'mini') : ''}</div></article>`;
  }
  function goalPanel() {
    const p = state.project;
    const live = state.cards.filter((x) => x.state === 'active' && !x.stale);
    const snapshot = pmic
      ? `现行规格与边界 ${live.filter(isSpecBaselineCard).length} 条　·　工程知识 ${live.filter(isKnowledgeBaseCard).length} 条`
      : `知识快照　R${state.version}　·　${live.length} 条现行`;
    const revise = btn('goal', 'R' + p.rev + ' · 修订', '', 'plain mini');
    const actions = !canEditGoal() ? tag('R' + p.rev + ' · 共同目标')
      : pmic && !isPlaceholderGoal(p.goal)
        ? `<span class="goal-head-actions">${btn('simplifyGoal', '✨ 精简', '', 'plain mini')}${revise}</span>`
        : revise;
    return `<section class="panel"><div class="panel-head"><h2>当前目标</h2>${actions}</div><div class="cardBody">${h(short(p.goal, 360))}</div>
 <div class="row"><div class="tiny">${snapshot}</div>
 ${pmic ? '' : btn('archiveProject', '结项归档并删除…', '', 'ghost mini')}</div></section>`;
  }
  const archiveCategories = {
    rules: '设计规范与边界约束', targets: '设计指标与交付规格', decisions: '架构与关键技术决定',
    lessons: '经验归纳与反例教训', evidence: '实测与仿真验证证据', pending: '未决问题与待核备查',
  };
  const archiveTiers = {
    verified: '已核实现行', needs_recheck: '上游换版需重验', unverified_draft: '未核草稿·仅备查', retired_trace: '已撤回留痕',
  };
  let activeArchiveId = '', archiveRequest = 0;
  const archiveExpandExceptions = pmic ? new Set() : null;
  let expandAllArchive = false;
  function resetArchiveExpansion() {
    expandAllArchive = false;
    archiveExpandExceptions.clear();
  }
  let archiveFilters = { q: '', category: '', tier: '' };
  const archiveTier = (tier) => Object.hasOwn(archiveTiers, tier)
    ? tag(archiveTiers[tier], 'archive-tier ' + tier) : tag('核对状态未知', 'warn');
  const archiveDisk = (item) => item.diskVerified ? tag('本机磁盘校验通过', 'ok') : tag('数据库账本可恢复', 'warn');
  const archiveCode = (c) => `<span class="mono">${h(c.code)} · R${h(c.rev)}</span>${archiveTier(c.tier)}`;
  function archiveReviewCard(c) {
    return `<article class="tile"><div class="cardline">${archiveCode(c)}</div>
      <h3>${h(c.title)}</h3>
      ${c.excerpt && c.excerpt !== c.title ? '<p class="muted">' + h(c.excerpt) + '</p>' : ''}
      ${c.verifyNote ? '<p class="amber">' + h(c.verifyNote) + '</p>' : ''}
      <label class="form-group"><span>归档分类 · ${h(c.code)}</span><select data-archive-cat="${h(c.id)}">
        ${Object.entries(archiveCategories).map(([key, label]) => option(key, label, c.category)).join('')}</select></label>
      ${c.canPromotePersonal && allowsPersonalCopy(c) ? `<label class="check"><input type="checkbox" name="promotePersonal" value="${h(c.id)}">
        <span>同时复制一份到本人知识（存为待核通用草稿）</span></label>` : ''}</article>`;
  }
  async function archiveProject() {
    const pid = project(), current = guardUI(true);
    const data = await post({ action: 'previewProjectArchive', projectId: pid });
    if (!current()) return;
    if (!pid || data.projectId !== pid || data.projectName !== state.project.name) return tell(projectHint);
    const blocked = !!data.blockers?.length;
    const body = note('结项后将清理活跃项目、任务与图纸。全部项目知识按 6 大工程分类永久写入本机 core/knowledge_archive/，包含离线 Markdown、JSON、SHA-256 校验和 SQLite 只增存档账本。未核草稿和失效项保留原核对状态，不会标为已核实。你的本人知识（M 编号）完全不受影响。') +
      verifyList('暂时无法结项，请先处理以下事项', data.blockers) +
      verifyList('保守核对与缺口提示', data.verifyNotes) +
      (pmic && data.architectures?.length ? note('同时封存项目架构与典型应用拓扑，共 ' + data.architectures.length + ' 版。') : '') +
      `<div class="row"><h3>归档清单 · ${data.cards.length} 张卡</h3>
        <small>将清理 ${h(data.runCount || 0)} 项任务 · ${h(data.drawingCount || 0)} 份图纸</small></div>
       <div class="archive-stats"></div>
       <div class="archive-review stack">${data.cards.map(archiveReviewCard).join('')}</div>` +
      (blocked ? '' : field('结项归档摘要（可选）', 'summary', data.summaryDraft, 2000, '', 4) +
        note('归档后将删除活跃项目，未提交的本地草稿也将清空。请确认已保存需要保留的内容。', true) +
        field('输入项目名称「' + data.projectName + '」确认结项删除', 'confirmName', '', 80, data.projectName, 0, true));
    const form = modal('结项归档并删除项目 · ' + data.projectName, body, blocked ? '' : '确认结项归档并删除活跃项目',
      blocked ? null : async (fd, f) => {
        const confirmName = fd.get('confirmName').trim();
        if (confirmName !== data.projectName) return tell('输入的项目名称不一致，请核对后再确认。');
        const categoryOverrides = Object.fromEntries(selects.filter((s) => !s.selectedOptions[0].defaultSelected)
          .map((s) => [s.dataset.archiveCat, s.value]));
        const res = await mutation({ action: 'archiveAndDeleteProject', confirmName, summary: fd.get('summary') || '',
          ...(data.previewDigest ? { previewDigest: data.previewDigest } : {}),
          categoryOverrides, promotePersonalIds: fd.getAll('promotePersonal') }, (f.dataset.rid ||= uid()));
        if (pmic) assistant?.dropProject?.(pid);
        for (const [id, job] of activeBgImports) {
          if (job.pid !== pid) continue;
          job.controller.abort();
          activeBgImports.delete(id);
        }
        clearDocWarnings(pid);
        if (!boundToProject(f)) return;
        close();
        f.remove();
        pendingCaptures.delete(pid);
        clearDrafts();
        if (firstKey() === pid) remember(res.nextProjectId || '');
        activeArchiveId = res.archiveId;
        archiveFilters = { q: '', category: '', tier: '' };
        page = pmic ? 'memory' : 'archive';
        if (pmic) libraryFilter = 'archive';
        await refresh(res.nextProjectId || '', true);
        window.scrollTo(0, 0);
        toast('项目已结项并删除，' + res.archivedCount + ' 张知识卡已归档。' +
          (res.promotedCount ? '另有 ' + res.promotedCount + ' 张已复制为本人待核草稿。' : ''));
      }, true);
    const selects = [...form.querySelectorAll('[data-archive-cat]')];
    const tally = () => {
      form.querySelector('.archive-stats').innerHTML = Object.entries(archiveCategories).map(([key, label]) =>
        `<span>${label}<b>${selects.filter((s) => s.value === key).length}</b></span>`).join('');
    };
    form.querySelector('.archive-review').onchange = tally;
    tally();
  }
  const inArchive = () => page === 'archive' || (pmic && page === 'memory' && libraryFilter === 'archive');
  function archivePage() {
    const stats = state.archiveStats || {};
    return (pmic ? '' : heading('本机知识存档', '已结项项目的知识按 6 大工程分类独立留档于本机，严格保留核对状态，随时检索、离线导出或按待核草稿引入新项目。',
      project() ? btn('archiveProject', '当前项目结项归档…', '', 'secondary') : btn('project', '＋ 新建知识项目', '', 'primary'))) +
      `<section class="panel archive-toolbar stack">
        <div class="cardline"><strong>${h(stats.storageLabel || '本机 core/knowledge_archive 独立存档库')}</strong>
          ${tag((stats.archiveCount || 0) + ' 个已结项项目', 'info')}${tag((stats.archivedCardCount || 0) + ' 张归档卡片')}</div>
        <div class="tools-row"><input id="archiveLookup" type="search" aria-label="检索知识存档" maxlength="200"
          placeholder="检索项目名、标题、正文、适用范围、标签或编号" value="${h(archiveFilters.q)}">
          <select id="archiveTierSel" aria-label="核对状态">${Object.entries({ '': '全部核对状态', ...archiveTiers })
            .map(([key, label]) => option(key, label, archiveFilters.tier)).join('')}</select></div>
        <div class="filters" role="group" aria-label="工程分类" id="archiveCatFilters">${Object.entries({ '': '全部', ...archiveCategories })
          .map(([key, label]) => btn('archiveCategory', label, key, key === archiveFilters.category ? 'sel' : '',
            'aria-pressed="' + (key === archiveFilters.category) + '"')).join('')}</div>
      </section>
      <div class="archive-layout"><aside id="archiveList" class="stack" aria-label="已结项项目"></aside>
        <div id="archiveDetail" class="stack"></div></div>`;
  }
  function archiveCard(archive, c, index) {
    const key = c.cardId || c.id, attr = 'data-archive="' + h(archive.archiveId) + '" data-kind="' + h(c.kind) + '"';
    const body = `
      ${clamp(c.body || c.excerpt, 'archive:' + archive.archiveId + ':' + key)}
      ${c.scope ? '<div class="muted">适用范围　' + h(c.scope) + '</div>' : ''}
      ${c.source ? '<div class="muted">来源定位　' + h(c.source) + '</div>' : ''}
      <div class="cardline">${(c.tags || []).map((v) => tag(v)).join('')}</div>
      ${c.verifyNote ? note(c.verifyNote, ['needs_recheck', 'unverified_draft'].includes(c.tier)) : ''}
      <div class="buttonbar">${allowsPersonalCopy(c) ? btn('restoreArchiveCard', '收入本人知识（存为待核）', key, 'mini secondary', attr + ' data-library="personal"') : ''}
      ${project() && !projectReadOnly() ? btn('restoreArchiveCard', '引入当前项目（存为待核）', key, 'mini ghost', attr + ' data-library="project"') : ''}</div>`;
    if (!pmic) return `<article class="tile archive-card">
      <div class="cardline">${archiveCode(c)}${tag(archiveCategories[c.category])}</div><h3>${h(c.title)}</h3>${body}</article>`;
    const bodyId = 'archive-body-' + c.category + '-' + index;
    const open = expandAllArchive !== archiveExpandExceptions.has(key);
    return `<article class="tile archive-card spec-index-card${open ? ' is-open' : ''}" data-kind="${h(c.kind)}" style="order:${index}">
      ${indexHeader(c, { action: 'toggleArchiveCard', key, bodyId, open,
        category: kindLabel(c) || archiveCategories[c.category], badges: archiveTier(c.tier) })}
      <div class="spec-index-body" id="${h(bodyId)}" ${open ? '' : 'hidden'}>${body}</div></article>`;
  }
  function archivedArchitecture(archive) {
    const arch = archive.latestArchitecture || archive.architectures?.reduce((latest, item) =>
      !latest || Number(item.rev) > Number(latest.rev) ? item : latest, null);
    if (!arch) return '';
    const report = renderArchMarkdown(arch.cleanMarkdown || arch.markdown, false);
    return `<details class="panel archive-architecture">
      <summary>封存项目架构与典型应用拓扑 · V${h(arch.rev)}</summary>
      <h3>${h(arch.title)}</h3>
      ${arch.topology ? renderArchSvg(arch.topology, false, {
        allowEdgeToggle: true, projectId: archive.projectId || archive.id, rev: arch.rev,
      }) : note('此版未封存典型应用拓扑。')}
      ${report.html}</details>`;
  }
  function archiveDetail(archive) {
    const { category, tier, q } = archiveFilters;
    const fold = (s) => s.normalize('NFKC').toLowerCase();
    const archiveText = fold([archive.projectName, archive.goal || '', archive.summary || ''].join('\n'));
    const terms = fold(q).split(/\s+/).filter((term) => term && !archiveText.includes(term));
    const cards = archive.cards.filter((c) => {
      if ((category && c.category !== category) || (tier && c.tier !== tier)) return false;
      if (!terms.length) return true;
      const text = fold([c.code, c.title, c.body, c.scope, c.source, ...(c.tags || [])].join('\n'));
      return terms.every((term) => text.includes(term));
    });
    const groups = Object.entries(archiveCategories).map(([id, label]) => {
      const rows = cards.filter((c) => c.category === id);
      return rows.length ? `<section class="archive-group stack"><h2>${label} · ${rows.length}</h2>
        ${pmic ? deckColumns(rows, (c, i) => archiveCard(archive, c, i)) : rows.map((c) => archiveCard(archive, c)).join('')}</section>` : '';
    }).join('');
    return `<section class="panel stack archive-overview">
      <div class="row"><h2>${h(archive.projectName)}</h2>${archiveDisk(archive)}</div>
      <div class="muted">${h(new Date(archive.archivedAt).toLocaleString('zh-CN'))} 归档 · ${h(archive.folderName)}</div>
      ${clamp(archive.goal, 'archive-goal:' + archive.archiveId, 4, 'div', 'wrap', '最终目标 R' + archive.goalRev)}
      ${archive.summary ? clamp(archive.summary, 'archive-summary:' + archive.archiveId, 5, 'div', 'wrap', '结项摘要') : ''}
      ${verifyList('归档核对与缺口提示', archive.verifyNotes)}
      <div class="buttonbar">${pmic && cards.length ? btn('toggleAllArchiveCards', expandAllArchive ? '叠放收起' : '展开全部',
        archive.archiveId, 'secondary mini', 'aria-expanded="' + expandAllArchive + '"') : ''}${btn('exportArchiveZip', '⬇ 下载离线存档包 (.zip)', archive.archiveId, 'secondary mini')}</div>
      </section>${pmic ? archivedArchitecture(archive) : ''}${groups || empty('没有符合条件的存档卡片', '请调整检索词、分类或核对状态。')}`;
  }
  function initArchive() {
    const box = $('archiveLookup');
    box.oninput = () => {
      archiveFilters.q = box.value;
      archiveRequest++;
      clearTimeout(timerSearch);
      timerSearch = setTimeout(() => { if (box.isConnected) loadArchives(); }, 180);
    };
    $('archiveTierSel').onchange = (e) => {
      archiveFilters.tier = e.target.value;
      loadArchives();
    };
    loadArchives();
  }
  async function loadArchives() {
    clearTimeout(timerSearch);
    const list = $('archiveList'), detail = $('archiveDetail'), request = ++archiveRequest;
    const current = () => request === archiveRequest && list.isConnected && inArchive();
    detail.textContent = '正在读取本机存档…';
    list.replaceChildren();
    try {
      const { archives } = await api({ read: 'archives', ...archiveFilters, q: archiveFilters.q.trim() });
      if (!current()) return;
      if (!archives.length) {
        detail.innerHTML = state.archiveStats?.archiveCount ? empty('没有匹配的项目', '试试其他检索词或筛选条件。') :
          empty('尚无结项存档', '结项后，可在这里查阅项目知识和归档时的核对记录。');
        return;
      }
      const selected = archives.some((item) => item.archiveId === activeArchiveId) ? activeArchiveId : archives[0].archiveId;
      list.innerHTML = archives.map((item) =>
        `<button type="button" class="archive-item" data-do="selectArchive" data-key="${h(item.archiveId)}"
          aria-current="${item.archiveId === selected}">
          <strong>${h(item.projectName)}</strong><small>${h(new Date(item.archivedAt).toLocaleDateString('zh-CN'))} 归档</small>
          <small>${h(item.cardCount ?? item.stats?.total ?? 0)} 张卡 · ${h(item.verifiedCount ?? item.stats?.verified ?? 0)} 张已核实</small>
          ${archiveDisk(item)}</button>`).join('');
      await selectArchive(selected);
    } catch (e) {
      if (current()) detail.innerHTML = note(e.message, true);
    }
  }
  async function selectArchive(id) {
    const detail = $('archiveDetail'), request = ++archiveRequest;
    const current = () => request === archiveRequest && detail.isConnected && inArchive();
    if (pmic && activeArchiveId !== id) resetArchiveExpansion();
    activeArchiveId = id;
    for (const item of $('archiveList').children) item.setAttribute('aria-current', String(item.dataset.key === id));
    detail.textContent = '正在读取存档详情…';
    try {
      const res = await api({ read: 'archive', id: activeArchiveId });
      if (!current()) return;
      const archive = res.archive || res;
      if (archive.archiveId !== id || !Array.isArray(archive.cards)) throw Error('存档详情不完整，请刷新后核对。');
      detail.innerHTML = archiveDetail(archive);
    } catch (e) {
      if (current()) detail.innerHTML = note(e.message, true);
    }
  }
  async function restoreArchiveCard(cardId, button) {
    const { archive: archiveId, library, kind } = button.dataset;
    if (library === 'project' && projectReadOnly()) return tell(readOnlyHint);
    if (!inArchive() || archiveId !== activeArchiveId || (library === 'project' && !project())) return tell(projectHint);
    const current = guardUI();
    const key = [archiveId, cardId, library, project()].join('|');
    const requestId = pendingRestores.get(key) || uid();
    pendingRestores.set(key, requestId);
    const res = await post({ action: 'restoreArchivedCard', archiveId, cardId, library,
      ...(library === 'project' ? { projectId: project() } : {}), requestId });
    if (pendingRestores.get(key) === requestId) pendingRestores.delete(key);
    if (!current()) return;
    await refresh(project(), true);
    const destination = !pmic ? '' : library === 'personal' ? '「本人跨项目知识」' :
      isSpecBaselineCard(card(res.id) || { kind }) ? '「目标与规格」' : '「本项目模块经验」';
    toast('已作为待核草稿（' + res.code + '）引入' + destination + '，请核对当前工况后再转现行。');
  }
  const pendingSpecLink = (count) => count
    ? btn('pendingSpecs', '规格待核 ' + count + ' 条 · 前往核对', '', 'plain mini') : '';
  function pendingLinks() {
    const drafts = state.cards.filter((c) => c.state === 'draft' && !c.stale);
    if (!pmic) return drafts.length ? btn('pendingCards', '知识待核 ' + drafts.length + ' 条 · 按需整理', '', 'plain mini') : '';
    const experience = drafts.filter(isProjectExperience).length;
    const personal = drafts.filter((c) => cardLibrary(c) === 'personal').length;
    return pendingSpecLink(drafts.filter(isSpecBaselineCard).length) +
      (experience ? btn('pendingCards', '模块经验待核 ' + experience + ' 条 · 按需整理', 'project', 'plain mini') : '') +
      (personal ? btn('pendingCards', '本人跨项目知识待核 ' + personal + ' 条 · 按需整理', 'personal', 'plain mini') : '');
  }
  function attention() {
    const items = team.attention(state.collab);
    for (const v of reviewData.items.filter((i) => i.state === 'proposed'))
      items.push(['reviewOpen', v.id, '审阅图纸', v.title]);
    for (const v of state.runs.filter(
      (x) => ['review', 'asking'].includes(x.state) || x.stale || ['failed', 'blocked'].includes(x.state),
    ))
      items.push(['run', v.id, v.stale ? '需复核' : labels[v.state], v.task]);
    for (const c of state.cards.filter((c) => c.state !== 'retired' && c.stale && (!pmic || page !== 'memory' || isKnowledgeBaseCard(c))))
      items.push(['card', c.id, '旧依据', c.title]);
    const pending = pendingLinks();
    return `<section class="panel"><div class="panel-head"><h2>需要你判断</h2>${tag(items.length + ' 项', items.length ? 'warn' : 'ok')}</div>
 ${
   items.length
     ? items
         .slice(0, 6)
         .map(
           ([op, id, why, title]) =>
             `<div class="note-card warn"><div class="tight amber">${h(why)}</div>${titleLink(op, title, id, 'attention', false)}</div>`,
         )
         .join('')
     : empty('没有待处理项', '需要取舍或核图时会出现在这里。')
 }
 ${pending ? '<div class="lineage">' + pending + '</div>' : ''}${items.length > 6 ? '<p class="muted tight">仅列前 6 项，全部记录可从左侧各区查阅。</p>' : ''}</section>`;
  }
  function runTile(r) {
    const last = r.steps.at(-1);
    return `<article class="tile"><div class="row"><div class="hgroup">${tag(flows[r.flow], 'info')}<small class="muted">${h(smallDate(r.updated))}</small></div>${r.stale ? status('stale') : status(r.state)}</div>
      ${titleLink('run', r.task, r.id, 'tile')}
      <div class="tail"><span>${r.done} / ${r.steps.length} 步已交付 · ${h(last.id)}</span>${btn('resume', '带入下一轮', r.id, 'mini ghost')}${btn('run', '看进度与成果', r.id, 'mini')}</div></article>`;
  }
  function usageLabel(usage) {
    if (!usage) return '';
    const items = [['input', '输入'], ['output', '输出'], ['thought', '思考']]
      .filter(([key]) => Number.isSafeInteger(usage[key]))
      .map(([key, label]) => label + ' ' + usage[key].toLocaleString('zh-CN'));
    const cost = items.length ? items.join(' / ') + ' tokens' : '未返回用量';
    return cost + (usage.elapsedMs == null ? '' : ' · ' + (usage.elapsedMs / 1000).toFixed(1) + ' 秒');
  }
  function totalUsage(s) {
    const rows = (s.agentSteps || []).map((item) => item.usage).filter(Boolean);
    if (!rows.length) return h(s.proof);
    const totals = {};
    for (const row of rows) {
      for (const [key, value] of Object.entries(row)) totals[key] = (totals[key] || 0) + value;
    }
    return '已回执 ' + rows.length + ' 步 · ' + h(usageLabel(totals));
  }
  function traceSteps(s) {
    if (!s.agentSteps?.length) return '';
    return `<ol class="agent-trail">${s.agentSteps.map((item) => {
      let text = '完成交付';
      if (item.action === 'search_knowledge') {
        const terms = [...item.queries, ...item.cardCodes].join('、');
        text = '二次查库 · ' + terms + ' → ' + (item.hits.join('、') || '未命中可用依据');
      } else if (pmic && item.action === 'use_skill') {
        text = `调用全局技能 · ${item.skill}${item.skillRef ? ' (' + item.skillRef + ')' : ''} · ${item.chars || 0} 字`;
      } else if (item.action === 'read_system_files') {
        text = ({ list: '浏览目录', search: '批量搜索', read: '片段精读' }[item.op] || '只读查阅') +
          (item.queries.length ? ' · ' + item.queries.join('、') : '') +
          ' · ' + item.files + ' 个文件 · ' + item.chars + ' 字' + (item.limited ? ' · 已达上限' : '');
      } else if (item.action === 'ask_engineer') text = '请工程师拍板 · ' + item.question;
      return `<li><span>${h(s.id)} / ${item.attempt > 1 ? h(item.attempt) + '.' : ''}${h(item.step)}</span><span>${h(text)}
        ${item.usage ? `<small>${h(usageLabel(item.usage))}</small>` : ''}</span></li>`;
    }).join('')}</ol>`;
  }
  function auditTable(rows) {
    if (!rows?.length) return '';
    return `<details class="read-audit"><summary>本地只读回执 · ${rows.length} 项</summary>
      <div class="audit-wrap"><table><thead><tr><th>操作</th><th>授权根 / 相对路径</th><th>行范围</th><th>文件字节</th><th>SHA-256 前 12 位</th><th>结果</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td>${h(row.op)}</td><td>${h([row.root, row.path].filter(Boolean).join('/') || '—')}</td>
        <td>${row.startLine ? h(row.startLine) + '–' + h(row.endLine) : '—'}</td><td>${row.path ? h(row.bytes) : '—'}</td>
        <td><code>${h(row.sha256 || '—')}</code></td><td>${h(window.CoreReview?.auditStatus?.(row) || row.status)}</td></tr>`).join('')}</tbody>
      </table></div></details>`;
  }
  function choiceCard(s, r, home = false) {
    const q = s.pendingChoice;
    if (s.state !== 'asking' || !q) return '';
    const identity = s.id + '-' + s.rev, w = role(s.worker);
    const draft = choiceDrafts.get(identity) || { selected: [], text: '' };
    const prefix = (home ? 'scene-' : 'record-') + identity;
    const worker = home ? btn('worker', '查看工作卡 →', s.id, 'plain mini') : '';
    return `<section class="choice-card" data-choice="${h(identity)}" data-run="${h(r.id)}" data-rev="${h(s.rev)}"
      data-project-id="${h(project())}" data-project-epoch="${projectEpoch}">
      <div class="row"><strong>${home ? '阻塞 · 待你拍板' : '待你拍板 · 员工提问'}</strong>${tag(w.name + ' · ' + w.role + '　' + s.id, 'warn')}</div>
      <div class="choice-lead">
        ${home ? clamp(r.task, prefix + ':task', 2, 'p', 'muted') : ''}
        ${clamp(q.question, prefix + ':question', 2, 'h3', '')}
        ${clamp(q.why, prefix + ':why', 3, 'p', 'choice-why')}
      </div>
      ${projectReadOnly() ? note(readOnlyHint) + worker :
        r.stale ? note('上游依据已经变化。请停止此步，按当前版本重新预览。', true) + worker :
        `<fieldset><legend>${q.multi_select ? '可多选，至少选一项' : '请选择一项'}</legend>
        <div class="choice-grid">${q.options.map((o) => `<label class="answer-option"><input type="${q.multi_select ? 'checkbox' : 'radio'}"
        name="${h(prefix)}" value="${h(o.id)}" ${draft.selected.includes(o.id) ? 'checked' : ''}>
        <span><b>${h(o.id)} · ${h(o.label)}</b><small>${h(o.tradeoff)}</small></span></label>`).join('')}</div></fieldset>
        ${field('补充说明 / 其他指示', 'customText', draft.text, 2000, '选填，可补充工况、依据或取舍理由', 2)}
        <div class="row choice-actions"><small>本轮进度已保存，答复后从当前步骤继续。</small>${btn('answerChoice', '提交选择并继续', s.id, 'primary')}${worker}</div>`}
    </section>`;
  }
  // Build in priority order, preserving the service's newest-first order within each class.
  function inboxItems() {
    const items = [];
    if (pmic && project()) {
      if (state.cadenceWatch?.status === 'changed')
        items.push({ kind: 'profile', source: 'drawing', id: 'cadence', title: 'Cadence 工程库有变更',
          detail: state.cadenceWatch.summary || '核对单元与本机导出原件的变化' });
      if (state.projectProfile?.pdkUpdateAvailable)
        items.push({ kind: 'profile', source: 'specs', id: 'pdk', title: '目标工艺库 · ' + pdkRevisionLabel(),
          detail: state.projectProfile.targetPdk?.code });
    }
    for (const r of state.runs) {
      if (pmic && r.dismissed) continue;
      for (const step of r.steps) {
        if (step.state === 'asking' && step.pendingChoice)
          items.push({ kind: 'choice', source: 'ai', run: r, step });
      }
    }
    for (const c of state.cards) {
      if (c.stale && c.state !== 'retired') items.push({ kind: 'stale', source: 'knowledge', card: c });
    }
    const notices = team.attention(state.collab);
    const listed = new Set(notices.filter(([op]) => op === 'teamProposalFocus').map(([, id]) => id));
    for (const p of pendingKnowledge()) {
      if (!listed.has(p.id)) notices.push(['teamProposalFocus', p.id,
        p.state === 'needs_detail' ? '需补充知识细节' : '待合入项目知识', proposalTitle(p)]);
    }
    for (const [action, id, label, title] of notices) {
      const kind = action === 'teamTakeoverFocus' ? 'takeover' : action === 'teamProposalFocus' ? 'proposal' : 'demand';
      items.push({ kind, source: kind === 'proposal' ? 'knowledge' : 'peer', id, label, title, action });
    }
    for (const item of reviewData.items) {
      if (item.state === 'proposed') items.push({ kind: 'review', source: 'drawing', item });
    }
    for (const r of state.runs) {
      if ((['failed', 'blocked'].includes(r.state) || (pmic && (r.summaryPaused ||
          (r.decisionDesk?.needsDecision && !r.steps.some((s) => s.state === 'asking' && s.pendingChoice))))) && !(pmic && r.dismissed))
        items.push({ kind: 'run', source: 'ai', run: r });
    }
    if (pmic) {
      const a = state.architectures?.[0];
      if (a) {
        const changedGoal = a.goalOutdated || (a.goalRev && a.goalRev !== state.project?.rev);
        const staleSpecs = Math.max(0, (a.staleRefCount || 0) - (changedGoal && a.goalOutdated ? 1 : 0));
        const detail = [a.status === 'needs_decision' && '待拍板',
          a.riskCount > 0 ? a.riskCount + ' 项风险待验证' : a.status === 'needs_verify' && '风险待验证',
          changedGoal && '目标已升版', staleSpecs > 0 && staleSpecs + ' 项依据有更新'].filter(Boolean).join(' · ');
        if (detail) items.push({ kind: 'architecture', source: 'arch', id: 'arch', title: '项目架构 V' + a.rev, detail, action: 'nav' });
      }
      const drafts = state.cards.filter((c) => c.state === 'draft' && !c.stale);
      for (const [id, label, action, count] of [
        ['specs', '规格', 'pendingSpecs', drafts.filter(isSpecBaselineCard).length],
        ['project', '模块经验', 'pendingCards', drafts.filter(isProjectExperience).length],
        ['personal', '本人跨项目知识', 'pendingCards', drafts.filter((c) => cardLibrary(c) === 'personal').length],
      ]) {
        if (count) items.push({ kind: 'drafts', source: id === 'specs' ? 'specs' : 'knowledge', id,
          title: label + '待核 ' + count + ' 条', action });
      }
    }
    return items;
  }
  function inboxCard(entry) {
    const { kind, source, card: c, run: r, step, item } = entry;
    const badge = `<span class="inbox-source">${{ ai: 'AI', knowledge: '知识', drawing: '图纸', peer: '同事', arch: '架构', specs: '规格' }[source]}</span>`;
    const attrs = `class="inbox-card" data-kind="${kind}" data-source="${source}"`;
    if (kind === 'choice')
      return `<article ${attrs} data-step="${h(step.id)}">${badge}${choiceCard(step, r, true)}</article>`;
    const key = 'inbox:' + kind + ':' + (c?.id || r?.id || item?.id || entry.id);
    let urgency, title, detail = '', buttons = '';
    if (pmic && kind === 'profile') {
      urgency = '待核对';
      title = titleLink('openProjectProfile', entry.title, entry.id, 'inbox');
      detail = entry.detail;
      const sync = entry.id === 'cadence' && profileWritable() &&
        (!cadenceIdentity() || cadenceIdentity() === state.cadenceEnv?.environmentIdentity);
      buttons = sync ? btn('acceptObservedScan', '确认同步快照', '', 'secondary mini') :
        btn('openProjectProfile', entry.id === 'pdk' ? '核对新版工艺' : '查看变更', entry.id, 'secondary mini');
    } else if (kind === 'stale') {
      urgency = '阻塞';
      title = titleLink('card', c.code + ' · ' + c.title + ' 需复查', c.id, 'inbox');
      detail = c.staleReasons?.[0]?.replace(/（K-[a-f0-9]{32}）/gi, '');
      buttons = btn('source', '查看传导链', c.id, 'mini ghost');
      if (cardWritable(c)) buttons += btn('edit', '复查', c.id, 'plain mini');
    } else if (kind === 'architecture' || kind === 'drafts') {
      urgency = kind === 'architecture' ? '待复核' : '待核';
      title = titleLink(entry.action, entry.title, entry.id, 'inbox');
      detail = entry.detail;
      if (pmic && kind === 'drafts') buttons = btn(entry.action, '去批量验核 →', entry.id, 'mini secondary');
    } else if (kind === 'proposal') {
      urgency = '待核验';
      title = titleLink(entry.action, entry.title, entry.id, 'inbox');
      detail = entry.label;
    } else if (source === 'peer') {
      urgency = '同事在等';
      title = titleLink(entry.action, entry.title, entry.id, 'inbox');
      detail = kind === 'takeover' ? '等待你确认职责移交' : entry.label;
      const demand = state.collab.demands?.find((d) => d.id === entry.id);
      if (demand?.resolvedMaterial) buttons += btn('inspect', '打开对照', demand.resolvedMaterial.id, 'mini ghost');
      buttons += btn(entry.action, kind === 'takeover' ? '处理申请' : '处理需求', entry.id, 'mini');
    } else if (kind === 'review') {
      urgency = '待审阅';
      title = clamp(item.title || item.subject, key, 2, 'h3', '');
      detail = [item.subject, item.major && 'V' + item.major, '候选 r' + item.rev].filter(Boolean).join(' · ');
      if (item.comparison || item.baseHash) buttons += btn('inspect', '打开对照', item.id, 'mini ghost');
      buttons += btn('reviewOpen', '审阅', item.id, 'plain mini');
    } else {
      urgency = pmic && r.summaryPaused ? '汇总暂停' : labels[r.state];
      if (pmic && kind === 'run') {
        const stage = maturityOf(r), desk = r.decisionDesk;
        title = titleLink('run', milestoneTitle(r), r.id, 'inbox') + (stage ? tag(maturityStages[stage][0], 'info') : '');
        detail = r.humanReason || (desk?.needsDecision && desk.stanceLabel &&
          (desk.stanceLabel + (desk.stanceReason ? ' · ' + desk.stanceReason : ''))) || r.reasons?.[0] || flows[r.flow];
      } else {
        title = clamp(r.task, key, 2, 'h3', '');
        detail = r.reasons?.[0] || flows[r.flow];
      }
      const refreshStep = pmic && !projectReadOnly() ? r.steps?.find((s) => s.canRefreshRetry) : null;
      if (refreshStep) buttons += refreshRetryButton(refreshStep, r, '↻ 按最新依据重试');
      buttons += btn('run', pmic ? '查看并裁决' : '查看工作', r.id, 'mini');
      if (pmic && !projectReadOnly() && !r.dismissed && (['failed', 'blocked'].includes(r.state) || r.stale || r.summaryPaused || r.decisionDesk?.needsDecision))
        buttons += btn('dismissRun', '关闭待办', r.id, 'mini ghost');
    }
    return `<div ${attrs}${c ? ' data-card="' + h(c.id) + '"' : ''}>
      <span class="urgency">${h(urgency)}</span><div class="inbox-subject">${title}
        ${detail ? clamp(detail, key + ':detail', 2, 'small', '') : ''}</div>
      <div class="buttonbar">${buttons}</div>${badge}</div>`;
  }
  function renderInbox() {
    const items = inboxItems();
    if (items.length <= 4) inboxExpanded = false;
    const visible = inboxExpanded ? items : items.slice(0, 4);
    if (pmic) {
      const count = $('inboxCount'), order = count.parentElement.querySelector('.inbox-sort-hint');
      count.className = 'chip ' + (items.length ? 'warn' : 'ok');
      if (!items.length) order?.remove();
      else if (!order) count.parentElement.insertAdjacentHTML('beforeend', '<small class="muted inbox-sort-hint">按紧急程度排序 ↓</small>');
    } else $('inbox').hidden = !items.length;
    $('inboxCount').textContent = items.length;
    $('choiceSpot').innerHTML = visible.filter((i) => i.kind === 'choice').map(inboxCard).join('');
    $('inboxRows').innerHTML = pmic && !items.length
      ? '<div class="cockpit-inbox-calm" role="status">✓ 当前无阻塞待办，可按下方建议继续推进研发</div>'
      : visible.filter((i) => i.kind !== 'choice').map(inboxCard).join('');
    const more = $('inboxMore');
    more.hidden = items.length <= 4;
    more.setAttribute('aria-expanded', String(inboxExpanded));
    more.textContent = inboxExpanded ? '收起' : '还有 ' + Math.max(0, items.length - 4) + ' 项';
  }
  function choiceDraft(box) {
    const identity = box.dataset.choice;
    const selected = [...box.querySelectorAll('input:checked')].map((o) => o.value);
    const text = box.querySelector('textarea').value;
    const last = choiceDrafts.get(identity);
    if (last && last.text === text && last.selected.join() === selected.join()) return last;
    const draft = { selected, text, rid: uid() };
    if (selected.length || text.trim()) choiceDrafts.set(identity, draft);
    else choiceDrafts.delete(identity);
    return draft;
  }
  async function answerChoice(id, button) {
    const box = button.closest('[data-choice]'), pid = project(), epoch = projectEpoch, current = guardUI();
    if (!boundToProject(box)) throw Error(projectHint);
    const draft = choiceDraft(box);
    if (!draft.selected.length) throw Error('请先选择一个方案。');
    box.inert = true;
    try {
      await post({ action: 'answerChoice', projectId: pid, id, rev: Number(box.dataset.rev),
        selectedOptionIds: draft.selected, customText: draft.text, requestId: draft.rid });
      if (epoch !== projectEpoch || stopped) return;
      if (choiceDrafts.get(box.dataset.choice) === draft) choiceDrafts.delete(box.dataset.choice);
      if (!current()) return refresh();
      if (!(await refresh(pid, true))) return;
      if ($('panel').open && $('panelForm').dataset.runid === box.dataset.run) await openRun(box.dataset.run, true);
      toast('已记录拍板结果，工作卡已重新入队。');
    } finally {
      box.inert = false;
    }
  }
  function agentCard(s) {
    const w = role(s.worker);
    const model = s.resolvedModel ? modelLabel(s.resolvedModel) : s.engine || '';
    const detail = s.live || s.pendingChoice?.question || s.title || w.brief || '';
    return `<button class="agent-card" data-do="worker" data-key="${h(s.id)}" data-step="${h(s.id)}"
      data-state="${h(s.state)}" title="${h([s.id, w.name, w.role, model, detail].filter(Boolean).join(' · '))}">
      <span class="agent-head"><b class="agent-avatar" aria-hidden="true">${h(short(w.role || w.name, 1, Infinity, ''))}</b>
        <span class="agent-name">${h(w.role)}<span> · ${h(w.name)}</span></span>
        <span class="agent-state">${h(labels[s.state] || s.state)}</span></span>
      ${model ? `<small class="model-label">${h(s.resolvedModel ? modelLabel(s.resolvedModel, true) : model)}</small>` : ''}
      <span class="agent-live">${h(detail)}</span></button>`;
  }
  function agentGroups() {
    const runs = activeRuns(), focus = currentRun(runs);
    if (!runs.length) {
      const last = state.runs[0];
      return `<div class="idle-work">
        <span>${last ? '最近一轮' : pmic ? '暂无运行中的 AI 设计与复核任务' : '还没有运行中的工作'}</span>
        ${last ? titleLink('run', last.task, last.id, 'board', false) + status(last.state) :
          pmic ? '<small>AI 作业会带入「目标与规格」中的现行硬边界和所选工程知识。可直接派工，也可先预览各岗工作包。</small>' :
          '<small>先预览岗位与依据，确认后再派工。</small>'}
        ${btn('goal', '查看目标 R' + state.project.rev, '', 'mini plain')}</div>`;
    }
    return runs.map((r) => `<section class="agent-group${r === focus ? ' focused' : ''}"
      data-run="${h(r.id)}" aria-label="${h(short(r.task, 90))}">
      <div class="agent-title">${titleLink('run', r.task, r.id, 'board', false)}
        <span>${h(flows[r.flow] || r.flow)}</span>${r.stale ? status('stale') : status(r.state)}
        <span class="agent-progress">${r.done} / ${r.steps.length} 步已交付</span></div>
      <div class="agent-grid">${r.steps.map(agentCard).join('')}</div></section>`).join('');
  }
  function focusRun(id) {
    if (!activeRuns().some((r) => r.id === id)) return tell('这轮工作已结束，可从工作记录查看交付。');
    if (!closeDrawer(false)) return;
    focusRunId = id;
    if (page !== 'home') nav('home');
    else {
      setMenu(false);
      renderRoles();
      renderWork();
    }
    const group = $(pmic ? 'liveRunPanel' : 'agentBoard').querySelector('.focused');
    group?.querySelector('[data-do=run]')?.focus({ preventScroll: true });
    group?.scrollIntoView({ block: 'nearest' });
  }
  function relatedDrawings(r) {
    const jobs = new Set(r?.steps.map((s) => s.id));
    const bases = new Set(r?.steps.map((s) => s.coreBasis).filter(Boolean));
    return reviewData.items.filter((d) => jobs.has(d.sourceJob) || bases.has(referenceKey(d)));
  }
  function outputDrawings() {
    if (pmic) return reviewData.items.filter((d) => d.comparison || d.baseHash)
      .sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt), 'en', { numeric: true }));
    const related = new Set(relatedDrawings(currentRun()));
    return reviewData.items
      .filter((d) => (d.comparison || d.baseHash) && (d.state !== 'approved' || d.isCurrent || related.has(d)))
      .sort((a, b) => Number(related.has(b)) - Number(related.has(a)) ||
        Number(b.state === 'proposed') - Number(a.state === 'proposed'));
  }
  function changeRows(d, comparison) {
    const label = [d.subject || d.title, comparison?.baseMajor ? 'V' + comparison.baseMajor + ' →' : '',
      d.major ? 'V' + d.major : '', labels[d.state]].filter(Boolean).join(' ');
    const rows = comparison?.rows || [];
    const heading = `<div class="change-caption">${clamp(label, 'change:' + d.id, 2, 'span', '')}<small>${h(comparison?.changed ?? rows.length)} 项</small></div>`;
    if (!rows.length) return heading + btn('inspect', '查看两版材料 →', d.id, 'plain mini');
    return heading + rows.map((row, index) => {
      const unit = row.unit ? ' ' + row.unit : '';
      const title = [row.group, row.name, row.before + unit, '→', row.after + unit].filter(Boolean).join(' ');
      return `<button class="change-row" data-do="inspect" data-key="${h(d.id)}" data-index="${index}"
        title="${h(title)}" aria-label="${h(title)}">
        <b>${h(row.name)}</b><span>${h(row.before)}${h(unit)}</span><i>→</i>
        <span>${h(row.after)}${h(unit)}</span><i>›</i></button>`;
    }).join('') + (comparison.omitted ? `<small>另有 ${h(comparison.omitted)} 项，请核对两版原件。</small>` : '');
  }
  // The list carries baseHash, while the verified comparison lives on the detail endpoint.
  // Keep only its rows between polls, never a cache of project geometry or waveforms.
  const comparisons = new Map();
  const comparisonFlights = new Map();
  function comparisonFor(d, epoch) {
    const key = referenceKey(d), flightKey = epoch + ':' + key;
    if (comparisons.has(key)) return Promise.resolve(comparisons.get(key));
    if (!comparisonFlights.has(flightKey)) {
      const flight = get('review', { id: d.id }).then((detail) => {
        if (referenceKey(detail) !== key) throw Error('材料已更新，请刷新后再查看。');
        if (!detail.comparison) throw Error(detail.comparisonWarning || '未找到可核实的基线。');
        if (epoch === projectEpoch && !stopped) comparisons.set(key, detail.comparison);
        return detail.comparison;
      }).finally(() => comparisonFlights.delete(flightKey));
      comparisonFlights.set(flightKey, flight);
    }
    return comparisonFlights.get(flightKey);
  }
  let changeObserver;
  function renderChanges() {
    changeObserver?.disconnect();
    const spot = $('changeSpot'), items = outputDrawings(), epoch = projectEpoch;
    const keys = new Set(items.map(referenceKey));
    for (const key of comparisons.keys()) if (!keys.has(key)) comparisons.delete(key);
    if (!items.length) {
      spot.innerHTML = empty('暂无可对照的改动', '候选图纸有接收基线后，可在这里查看差异。');
      return;
    }
    spot.replaceChildren();
    changeObserver = new IntersectionObserver((entries, observer) => {
      for (const { target, isIntersecting } of entries) {
        if (!isIntersecting || !target.isConnected || epoch !== projectEpoch) continue;
        observer.unobserve(target);
        const d = items[Number(target.dataset.position)];
        comparisonFor(d, epoch).then((comparison) => {
          if (!target.isConnected || epoch !== projectEpoch || stopped) return;
          target.innerHTML = changeRows(d, comparison);
        }).catch((e) => {
          if (target.isConnected && epoch === projectEpoch && !stopped)
            target.innerHTML = btn('reviewOpen', d.title || d.subject, d.id, 'plain mini') + note(e.message, true);
        });
      }
    });
    items.forEach((d, index) => {
      const section = document.createElement('section');
      const comparison = d.comparison || comparisons.get(referenceKey(d));
      section.dataset.position = index;
      section.innerHTML = comparison ? changeRows(d, comparison) :
        btn('inspect', (d.subject || d.title) + ' · 打开对照', d.id, 'mini plain');
      spot.append(section);
      if (!comparison) changeObserver.observe(section);
    });
  }
  function newKnowledge() {
    const cards = pmic ? state.cards.filter((c) => isProjectExperience(c) && c.state !== 'retired')
      .sort((a, b) => String(b.at || '').localeCompare(String(a.at || ''), 'en', { numeric: true })).slice(0, 8)
      : state.cards.filter((c) => c.state !== 'retired' && (c.origin === 'worker' ||
        c.origin === 'review' || c.reviewId || c.sourceKey?.startsWith('review|')))
        .sort((a, b) => String(b.at || '').localeCompare(String(a.at || '')));
    if (!cards.length) return pmic ? empty('尚无模块经验', '可从作业交付或图纸审阅中提炼。')
      : empty('尚无新提取的知识', 'AI 整理稿与审阅意见会显示在这里。');
    return cards.map((c) => {
      const verify = cardWritable(c) && (c.stale || c.state === 'draft');
      return `<article class="knowledge-row" data-card="${h(c.id)}">
        <span class="mono">${h(c.code)} · R${h(c.rev)}</span>
        ${titleLink('card', c.title, c.id, 'output', false)}${statusCard(c)}
        <span class="knowledge-actions">
          ${absorbButton(c)}${promoteButton(c)}
          ${verify ? btn('edit', c.stale ? '重验修订' : '核对', c.id, 'plain mini') : ''}
          ${btn('source', '看来源', c.id, 'plain mini')}</span></article>`;
    }).join('');
  }
  function recentNotes() {
    const drafts = state.cards.filter((c) => c.origin === 'human' && !c.reviewId && c.state === 'draft' && !c.stale);
    if (!drafts.length) return '';
    return `<div class="recent-note">${btn('pendingCards', '待整理记录 · ' + drafts.length, '', 'mini ghost')}
      ${titleLink('card', drafts[0].title, drafts[0].id, 'recent', false)}
      ${btn('distill', '让 AI 整理', '', 'mini plain')}</div>`;
  }
  const archVersion = () => state.architectures?.length ? 'V' + state.architectures[0].rev : '待规划';
  const isProjectExperience = (c) => cardLibrary(c) === 'project' && isKnowledgeBaseCard(c);
  function lifecycleStrip() {
    const currentSpecs = state.cards.filter((c) => isSpecBaselineCard(c) && c.state === 'active' && !c.stale);
    const baselines = reviewData.items.filter((d) => d.isCurrent && d.state === 'approved');
    const experience = state.cards.filter((c) => isProjectExperience(c) && c.state !== 'retired');
    const latest = state.architectures?.[0];
    const risks = latest?.riskCount || latest?.openRisks?.length || 0;
    const attention = risks || latest?.goalOutdated || latest?.staleRefCount ||
      ['needs_verify', 'needs_decision'].includes(latest?.status);
    const aiReviewed = latest?.status === 'verified' && !latest.engineeringVerified;
    const archState = aiReviewed ? 'info' : attention ? 'risk' : latest?.status === 'verified' && latest.engineeringVerified ? 'verified' : 'neutral';
    return [
      ['specs', '目标 R' + state.project.rev],
      ['arch', '项目架构 ' + archVersion() + (risks ? ' · ' + risks + ' 项风险' : '') +
        (aiReviewed ? ' · AI 复核完成（待仿真）' : ''),
        'data-status="' + archState + '"'],
      ['specs', '现行规格 ' + currentSpecs.length + ' 条', 'data-status="active"'],
      ['review', '图纸基线 ' + baselines.length + ' 份'],
      [state.runs.length && !activeRuns().length ? 'runs' : 'flow', 'AI 作业 ' + state.runs.length + ' 轮'],
      ['memory', '模块经验 ' + experience.length + ' 条'],
    ].map(([key, label, attrs]) => btn('nav', label, key, 'ghost mini', attrs)).join('');
  }
  // Older state snapshots only include architecture metadata. Keep one in-flight
  // request per latest revision, and never let a late reply replace a newer map.
  let cockpitArchCache, cockpitSignalFlowOpen = false;
  const archPhaseLabels = { P1: 'P1 底座基准与功率级', P2: 'P2 核心控制与调制环路', P3: 'P3 保护监测与时序逻辑' };
  function cockpitArchitecture(requireDetail = false) {
    const a = state.architectures?.[0];
    if (!a) return null;
    const key = project() + ':' + a.rev;
    let entry = cockpitArchCache?.key === key ? cockpitArchCache : null;
    if (entry?.topology) return { ...a, ...entry };
    // The projection omits Markdown and pins. Fetch the full version for comparison or expansion.
    const projected = Array.isArray(a.blocks) || Array.isArray(a.pins) || a.topology
      ? cleanArchTopology(a.topology || a) : null;
    const compareShared = state.collab?.sharedArchitecture && !projectReadOnly() && !a.markdown;
    if (!entry && projected && !requireDetail && !compareShared &&
        (!cockpitSignalFlowOpen || a.topology || Array.isArray(a.pins)))
      return { ...a, topology: projected, projected: !a.topology };
    if (!entry) {
      entry = cockpitArchCache = { key, loading: true };
      entry.ready = get('architecture', { rev: a.rev }).then(({ projectId, architecture }) => {
        if (projectId !== project() || architecture?.rev !== a.rev) throw Error(projectHint);
        // Retain raw pin metadata and all risks when comparing the shared version.
        entry.detail = architecture;
        entry.topology = cleanArchTopology(architecture.topology);
        entry.openRisks = architecture.openRisks || [];
      }).catch(() => { entry.failed = true; }).finally(() => {
        entry.loading = false;
        const latest = state.architectures?.[0];
        if (!stopped && cockpitArchCache === entry && page === 'home' && $('moduleCoverageMap') &&
            latest?.rev === a.rev && (!projected || cockpitSignalFlowOpen || compareShared || entry.failed)) renderCockpit();
      });
    }
    // Keep the coverage pills visible, but don't replace a diagram just as the
    // engineer starts zooming it. Fall back to the projection on a failed read.
    if (projected) return { ...a, topology: projected, projected: true, ready: entry.ready,
      loadingDiagram: entry.loading, failed: Boolean(entry.failed) };
    return { ...a, ...entry };
  }
  async function fullCockpitArchitecture(a) {
    const current = guardUI(true);
    await cockpitArchitecture(true)?.ready;
    if (!current() || page !== 'home') return;
    if (state.architectures?.[0]?.rev !== a.rev) {
      tell('架构已变化，请重新选择模块。');
      return;
    }
    const full = cockpitArchitecture();
    if (full.failed || full.projected || !full.detail) {
      tell('无法读取完整架构，请重新读取后再派工。');
      return;
    }
    return full;
  }
  function archSectionName(title) {
    return title.replace(/^\s*(?:\d+(?:[.、．]\d+)*[.、．\s]+|[一二三四五六七八九十]+[、.．\s]+|第[一二三四五六七八九十\d]+(?:部分|[章节部])[、.．：:\s]*|[（(][一二三四五六七八九十\d]+[）)]\s*)/, '').trim();
  }
  function formatMilestoneTitle(task, flow, deliveryTarget) {
    const text = String(task || '').split(/\n\s*(?:职责与信号边界|【关联项目目标)/, 1)[0];
    let m = text.match(/开展\s*「([^」\n]+)」\s*(?:子模块设计|(M[1-4])\b[^，。\n]*深化迭代)/);
    if (m) {
      const name = archSectionName(m[1]).replace(/\s*[·\-—]\s*子模块设计$/, '').trim();
      return name + ' · ' + (m[2] ? m[2] + ' 深化迭代' : '子模块设计');
    }
    if ((m = text.match(/局部刷新项目架构\s*V(\d+)/))) return '项目架构 V' + m[1] + ' · 局部刷新';
    if ((m = text.match(/依据项目架构\s*V(\d+)(?:《[^》]*》)?执行\s*Bottom-Up\s*模块实算反哺校准/)))
      return '项目架构 V' + m[1] + ' · 模块实算反哺校准';
    if ((m = text.match(/按已拍板胜出架构路线「([^」]+)」展开全芯片系统架构/)))
      return '全芯片架构拆解 · ' + short(m[1], 32, Infinity, '');
    if (/候选系统架构路线[\s\S]*?定量比选/.test(text)) return '多架构路线定量比选';
    if ((m = text.match(/根据图纸「([^」]+)」[\s\S]*?修订项目架构/))) return '按图纸「' + m[1] + '」修订项目架构';
    if ((m = text.match(/根据材料\s+(\S+)\s+V(\d+)[\s\S]*?继续优化/))) return m[1] + ' V' + m[2] + ' · 持续优化';
    const first = text.replace(/【[^】]*】|一、任务意图[：:]?/g, '').split('\n').map((s) => s.trim()).find(Boolean);
    return first ? short(first, 54, Infinity, '') : deliveryTarget === 'architecture' ? '项目架构规划' : flows[flow] || 'AI 作业';
  }
  const milestoneTitle = (r) => r.milestoneTitle || formatMilestoneTitle(r.task, r.flow, r.deliveryTarget);
  function modulePhraseMatches(text, phrase) {
    // An ASCII identifier must end at a boundary even inside a mixed-language label.
    if (!phrase) return false;
    for (let i = text.indexOf(phrase); i !== -1; i = text.indexOf(phrase, i + 1)) {
      if (/^[a-z0-9]/.test(phrase) && i && /[a-z0-9]/.test(text[i - 1])) continue;
      if (/[a-z0-9]$/.test(phrase) && /[a-z0-9]/.test(text.charAt(i + phrase.length))) continue;
      return true;
    }
    return false;
  }
  function moduleMatcher(label) {
    // Keep meaningful CJK stems and whole abbreviations, so e.g. HS Driver
    // doesn't also light up LS Driver, and a single pin letter is never enough.
    const name = label.normalize('NFKC');
    const stem = name.replace(/\([^)]*\)/g, '').trim();
    // A multi-word alias is a phrase, not independent words such as "side" or "amplifier".
    const parts = name.split(/[与和及、/()·+]+/).map((s) => s.trim());
    const generic = /^(?:driver|control|power|block|module|电路|控制|模块|驱动|单元|电源|采样|反馈|保护|偏置|基准|启动|逻辑|接口|检测|监测|调节|环路|补偿|比较|输出|输入|开关|时钟|转换|管理|核心|网络|通道|电压|电流|温度|功率)$/i;
    const tokens = [...new Set([name, stem, ...parts, ...(name.match(/\b[A-Z][A-Z0-9]+\b/g) || [])])]
      .filter((s) => s.length >= 2 && (s === name || !generic.test(s)));
    const matcher = (terms) => {
      const lower = terms.map((s) => s.toLowerCase());
      const words = new Set(lower.filter((s) => /^[a-z0-9]+$/.test(s)));
      const phrases = lower.filter((s) => !words.has(s));
      return (value) => {
        const text = String(value || '').normalize('NFKC').toLowerCase();
        return phrases.some((s) => modulePhraseMatches(text, s)) ||
          (words.size && text.match(/[a-z0-9]+/g)?.some((word) => words.has(word)));
      };
    };
    const mentions = matcher(tokens);
    // A summary can mention adjacent circuits. Require a full name, stem or acronym there.
    const inExcerpt = matcher(tokens.filter((s) => s === name || s === stem || /^[A-Z]{3,}$/.test(s)));
    return { mentions, inExcerpt };
  }
  function moduleStem(text) {
    return text.replace(/\([^)]*\)/g, '').replace(/(?:模块|单元|电路|设计)+$/, '').trim();
  }
  function moduleTextOwner(blocks) {
    const normalize = (s) => String(s || '').normalize('NFKC').toLowerCase().trim().replace(/\s+/g, ' ');
    const stem = moduleStem;
    const labels = blocks.map((block) => {
      const name = normalize(block.name);
      return { block, name, key: stem(name), ...moduleMatcher(block.name) };
    });
    // Compare every field against the whole graph. Repeated weak hints cannot beat
    // a full module name, and tied siblings never share a delivery.
    return (values, explicit = false, excerpt = '') => {
      const fields = values.filter(Boolean).map((value) => {
        const text = normalize(value).replace(/^\d+(?:[.、]\d+)*[.、\s]+/, '');
        return { text, topic: stem(text), excerpt: false };
      });
      if (excerpt) fields.push({ text: normalize(excerpt), excerpt: true });
      let match, best = 0;
      for (const { block, name, key, mentions, inExcerpt } of labels) {
        let score = 0;
        for (const field of fields) {
          const { text, topic } = field;
          const rank = name === text ? 5 : key && key === topic ? 4 :
            modulePhraseMatches(text, name) ? 3 :
            (key.length >= 2 && modulePhraseMatches(text, key)) ||
            (explicit && topic.length >= 2 && modulePhraseMatches(name, topic)) ? 2 :
            !explicit && (field.excerpt ? inExcerpt : mentions)(text) ? 1 : 0;
          score = Math.max(score, rank);
        }
        if (score > best) { match = block; best = score; }
        else if (score === best) match = undefined;
      }
      return match;
    };
  }
  function moduleRunOwner(r, blocks, resolve = moduleTextOwner(blocks)) {
    if (r.deliveryTarget === 'architecture' || r.taskTier === 'system') return;
    const id = r.coreBlockId || r.steps?.find((s) => s.coreBlockId)?.coreBlockId;
    if (id) return blocks.find((b) => b.id === id);
    const task = (r.task || '').split(/\n\s*(?:职责与信号边界|【关联项目目标)/, 1)[0];
    const target = task.match(/开展\s*「([^」\n]+)」\s*(?:子模块设计|M[1-4]\b[^，。\n]*深化迭代)/)?.[1];
    return resolve([target || task || r.milestoneTitle], !!target);
  }
  function moduleOwners(architecture, fallback) {
    const graph = architecture?.topology?.blocks || architecture?.blocks;
    const blocks = (Array.isArray(graph) ? graph : [fallback]).filter((b) => typeof b?.name === 'string' && b.name.trim());
    const resolve = moduleTextOwner(blocks), cache = new Map(), byJob = new Map();
    for (const r of state.runs || []) {
      if (r.id) byJob.set(r.id, r);
      for (const step of r.steps || []) if (step.id) byJob.set(step.id, r);
    }
    const sameRevision = (r) => !architecture?.rev || !r.coreArchRev || Number(architecture.rev) === Number(r.coreArchRev);
    const run = (r) => {
      if (!cache.has(r)) cache.set(r, sameRevision(r) && !(r.taskTier === 'subblock_opt' && isArchRouteEval(r))
        ? moduleRunOwner(r, blocks, resolve) : undefined);
      return cache.get(r);
    };
    const material = (item) => {
      if (!cache.has(item)) {
        const source = byJob.get(item.sourceJob);
        if (source && !sameRevision(source)) return;
        const fields = [item.subject, item.title, ...(Array.isArray(item.tags) ? item.tags : [item.tags])];
        cache.set(item, (source && run(source)) || resolve(fields, false, item.excerpt));
      }
      return cache.get(item);
    };
    return { run, material };
  }
  function matchModuleProgress(block, { reconcileCards, restrictedJobs, architecture = state.architectures?.[0],
                                     owners = moduleOwners(architecture, block) } = {}) {
    const belongs = (owner) => owner === block || (block.id && owner?.id === block.id);
    const drawing = (d) => !(reconcileCards && (d.localOnly || restrictedJobs?.has(d.sourceJob))) &&
      belongs(owners.material(d));
    const material = reviewData.items?.find((d) =>
      (d.state === 'proposed' || (d.state === 'approved' && d.isCurrent)) && drawing(d)) ||
      reviewData.sandboxes?.find(drawing);
    const matchedRun = state.runs.find((r) => !r.localOnly && !['failed', 'stopped'].includes(r.state) &&
      belongs(owners.run(r)));
    let sandbox;
    if (material) {
      const tier = material.sourceCurrent === false || material.stale ? 'recheck' :
        material.state === 'approved' && material.isCurrent ? 'accepted' : 'verified';
      const isSandbox = material.state === 'sandbox' || !reviewData.items?.includes?.(material);
      const checks = Array.isArray(material.checks) ? material.checks : [];
      const passedChecks = checks.filter((c) => c.status === 'passed').length;
      const pillSub = tier === 'accepted' ? '已接收' : tier === 'recheck' ? '需复查' :
        isSandbox && !passedChecks ? '本机推演' : '验证中';
      const evidence = `${isSandbox ? '沙盒' : '图纸'} ${material.code || material.id} · r${material.rev}` +
        (isSandbox ? `（通过 ${passedChecks}/${checks.length}）` : '');
      const sourceRun = material.sourceJob ? state.runs?.find((r) => !r.localOnly &&
        (r.id === material.sourceJob || r.steps?.some((s) => s.id === material.sourceJob))) : undefined;
      const sourceRunId = matchedRun?.id || sourceRun?.id || '';
      const progress = { block, tier, isSandbox, checks, passedChecks, materialId: material.id, matchedRun, sourceRunId, pillSub, evidence };
      // Keep the local map clickable, but don't let an unverified sandbox hide a delivered calculation.
      if (!reconcileCards || !isSandbox || passedChecks || tier === 'recheck') return progress;
      sandbox = progress;
    }
    if (matchedRun) {
      const delivered = matchedRun.steps?.findLast((s) => s.phase === 'work' &&
        !['research', 'feasibility'].includes(s.worker) && (s.resultVersion > 0 || s.resultHash ||
          s.history?.some((entry) => entry.kind === 'result' && entry.text?.trim())));
      const tier = matchedRun.stale || ['stale', 'blocked'].includes(matchedRun.state) ? 'recheck' :
        delivered && ['done', 'approved', 'review'].includes(matchedRun.state) ? 'designed' : 'designing';
      if (sandbox && tier !== 'designed') return sandbox;
      // conclusionBrief is the last delivery, which may be the independent review or knowledge summary.
      const runSummary = reconcileCards && matchedRun.conclusionBrief && matchedRun.steps?.at(-1) !== delivered;
      const evidence = ['作业 ' + matchedRun.id, !runSummary && delivered?.id].filter(Boolean).join(' · ');
      const isAnalysis = matchedRun.deliveryTarget === 'analysis';
      return { block, matchedRun, tier, evidence, isAnalysis, pillSub: tier === 'designed' && isAnalysis ? '已分析' : undefined };
    }
    if (sandbox) return sandbox;
    const experience = (reconcileCards || state.cards).find((c) =>
      c.state !== 'retired' && !isRefInventoryCard(c) && isProjectExperience(c) &&
      belongs(owners.material(c)));
    if (!experience) return { block, tier: 'pending' };
    return { block, cardId: experience.id, tier: experience.stale || experience.state === 'draft' ? 'recheck' : 'designed',
      evidence: `经验卡 ${experience.code || experience.id} · R${experience.rev}` };
  }
  function moduleCoverageMap(a, modules, covered, diagram) {
    if (!a) return `<div class="panel-head"><h2 id="coverageTitle">芯片模块覆盖地图 · 待建立系统架构</h2></div>
      <p class="cockpit-guidance">${projectReadOnly() ? h(readOnlyHint) :
        '中途切入可直接用绑定模块、图纸或简述生成信号流图。也可以从全芯片规划开始。'}</p>
      <div class="buttonbar">
        ${btn('openSignalFlowModal', '⚡ 快速生成模块信号流图', '', 'primary mini')}
        ${btn('openExternalLibrary', '📁 导入外部知识库 / Skill 库', '', 'secondary mini')}
        ${btn('newArchEvalFlow', '🧭 多架构路线比选', '', 'secondary mini')}
        ${btn('newArchFlow', '🏛 发起全芯片系统架构规划', '', 'secondary mini')}
      </div>`;
    const acceptedCount = modules.filter((m) => m.tier === 'accepted').length;
    const verifiedCount = modules.filter((m) => m.tier === 'verified').length;
    const designedCount = modules.filter((m) => m.tier === 'designed').length;
    const recheckCount = modules.filter((m) => m.tier === 'recheck').length;
    const count = modules.length ? tag('已接收 ' + acceptedCount + ' / ' + modules.length + ' 模块',
      acceptedCount === modules.length && modules.length ? 'ok' : 'info') : '';
    const canShow = a.topology?.blocks?.length || a.topology?.pins?.length;
    const toggle = canShow ? btn('toggleCockpitSignalFlow', cockpitSignalFlowOpen ? '收起信号流图' : '🔀 展开信号流图',
      '', 'secondary mini', `aria-expanded="${cockpitSignalFlowOpen}"`) : '';
    const preview = !canShow || !cockpitSignalFlowOpen ? '' : a.loadingDiagram
      ? '<p class="cockpit-guidance" role="status">正在读取信号流图与引脚…</p>'
      : `<div class="cockpit-signal-flow">${diagram?.html ?? renderArchSvg(a.topology, true, { rev: a.rev })}</div>`;
    const heading = `<div class="panel-head"><h2 id="coverageTitle">芯片模块覆盖地图</h2><div class="cardline">
      ${count}${covered > 0 && !a.failed && !a.localOnly ? btn('reconcileArchFromModules', '🔄 模块实算反哺架构', String(a.rev), 'secondary mini') : ''}
      ${toggle}${btn('nav', '查看架构框图 V' + a.rev + ' →', 'arch', 'plain mini')}</div></div>${preview}`;
    if (a.loading) return heading + '<p class="cockpit-guidance" role="status">正在读取片内模块…</p>';
    if (a.failed) return heading + note('暂时无法读取完整架构。') + btn('retryCockpitArch', '重新读取', '', 'mini');
    if (!modules.length) return heading + '<p class="cockpit-guidance">本版架构尚无片内模块，请在项目架构中核对模块划分与信号边界。</p>';
    const dot = (tier) => `<i class="tier-dot" data-tier="${tier}" aria-hidden="true"></i>`;
    // Preserve the established designed / verified DOM keys for delivery and entry into verification.
    const labels = moduleProgressLabels;
    const filterTitles = { accepted: '已接收', verified: '验证中', designed: '有材料', recheck: '需复查' };
    const filter = (tierKey, count) => btn('filterCockpitTier', filterTitles[tierKey] + ' ' + count, tierKey,
      'mini ghost' + (cockpitTierFilter === tierKey ? ' sel' : ''), `aria-pressed="${cockpitTierFilter === tierKey}"`);
    const filters = `<div class="cockpit-tier-filters">
      ${filter('accepted', acceptedCount)}${filter('verified', verifiedCount)}
      ${filter('designed', designedCount)}${recheckCount ? filter('recheck', recheckCount) : ''}</div>`;
    const details = cockpitTierFilter ? `<div class="cockpit-tier-evidence" id="cockpitTierEvidence" role="region" aria-label="成熟度证据明细">
      <div class="row"><b>${h(filterTitles[cockpitTierFilter] || labels[cockpitTierFilter])} · 证据明细</b>${btn('filterCockpitTier', '显示全部', '', 'plain mini')}</div>
      ${modules.filter((m) => m.tier === cockpitTierFilter).map((m) => {
        const jump = m.materialId ? btn('reviewOpen', '查看图纸/沙盒', m.materialId, 'mini secondary') :
          m.matchedRun?.id ? btn('run', '查看作业', m.matchedRun.id, 'mini secondary') :
          m.cardId ? btn('card', '查看经验卡', m.cardId, 'mini secondary') : '';
        return `<div class="row"><span>${h(m.block.name)} · ${h(m.evidence)}</span>${jump}</div>`;
      }).join('') || '<small class="muted">暂无符合条件的模块。</small>'}</div>` : '';
    const pills = modules.map((m) => {
      const { block: b, tier, evidence } = m;
      const title = [b.name, b.phase, m.pillSub || labels[tier], evidence, b.summary, b.targets, b.interface,
        b.signals?.join(' · ')].filter(Boolean).join(' · ');
      const phase = b.phase ? `<em class="module-phase" data-phase="${h(b.phase)}">${h(b.phase)}</em>` : '';
      const dimmed = cockpitTierFilter && cockpitTierFilter !== tier ? ' data-dimmed="true"' : '';
      return `<button type="button" class="module-pill" data-tier="${tier}" data-group="${h(b.group)}"${dimmed}
        data-do="cockpitModule" data-key="${h(b.id)}" title="${h(title)}">${dot(tier)}${phase}<b>${h(b.name)}</b><small>${h(m.pillSub || labels[tier])}</small></button>`;
    });
    return heading + filters + details + `<div class="cockpit-legend">
      ${Object.entries(labels).map(([tier, label]) => `<span>${dot(tier)}${label}</span>`).join('')}</div>
      <div class="module-coverage-grid">${pills.join('')}</div>`;
  }
  const moduleProgressLabels = { pending: '待设计', designing: '设计中', designed: '已交付', verified: '验证中', accepted: '已接收', recheck: '需复查' };
  function runMilestones() {
    const active = new Set(activeRuns());
    const recent = state.runs.filter((r) => !active.has(r) || r.done > 0).slice(0, 5);
    const heading = `<div class="panel-head"><h2 id="milestonesTitle">已完成研发脉络</h2>
      ${state.runs.length ? btn('nav', '全部 ' + state.runs.length + ' 轮记录 →', 'runs', 'plain mini') : ''}</div>`;
    if (!recent.length) return heading + `<p class="cockpit-guidance">${state.runs.length ? '首轮作业执行中，交付后将在此显示。' :
      '尚未发起 AI 研发作业 · 可从右侧「建议下一步推进」一键启动首轮架构或模块设计'}</p>`;
    return heading + '<div class="milestone-list">' + recent.map((r) => {
      const roundNo = state.runs.length - state.runs.indexOf(r);
      const archRevs = (state.architectures || []).filter((av) => av.runId === r.id).map((av) => 'V' + av.rev);
      const cardCount = r.producedCardCount ?? state.cards.filter((c) =>
        c.state !== 'retired' && r.steps.some((s) => s.id === c.sourceJob)).length;
      const badges = [
        archRevs.length && tag('🏛 生成项目架构 ' + archRevs.join('/'), 'ok'),
        cardCount > 0 && tag('✨ 沉淀 ' + cardCount + ' 张经验卡', 'info'),
        r.deliveryTarget === 'analysis' && r.done > 0 && tag('🔬 专项分析', 'info'),
        r.summaryPaused ? tag('汇总暂停', 'warn') : r.stale ? status('stale') : status(r.state),
      ];
      return `<article class="milestone-card">
        <div class="milestone-heading"><small class="milestone-round">第 ${roundNo} 轮</small>
          ${titleLink('run', milestoneTitle(r), r.id, 'milestone', false)}</div>
        <div class="cardline">${badges.filter(Boolean).join('')}</div>
        ${r.conclusionBrief ? '<p class="milestone-brief">' + h(r.conclusionBrief) + '</p>' : ''}</article>`;
    }).join('') + '</div>';
  }
  function buildRelayCards(a, modules, covered) {
    const cards = [], lastRun = state.runs[0];
    const add = (title, detail, action) => {
      if (action) cards.push(`<article class="relay-card"><h4>${h(title)}</h4><p>${h(detail)}</p>${action}</article>`);
    };
    if (!a && !projectReadOnly()) add('🏛 建立全芯片顶层系统架构',
      `依据目标 R${state.project.rev} 与规格标尺比选路线。已有主路线时，可直接分解四本总账与模块任务书。`,
      '<div class="buttonbar">' + btn('newArchEvalFlow', '🧭 多架构路线比选', '', 'secondary mini') +
        btn('newArchFlow', '发起架构规划 →', '', 'primary mini') + '</div>');
    if (lastRun?.nextStep && !activeRuns().includes(lastRun) && !lastRun.stale && !['failed', 'stopped'].includes(lastRun.state))
      add('🎯 接续上一轮建议下一步', lastRun.nextStep, btn('relayNextStep', '接力推进 →', lastRun.id, 'primary mini'));
    else if (a?.openRisks?.length) add('⚠️ 攻克架构待验证风险', a.openRisks[0],
      btn('relayArchRisk', '专项核算 →', a.rev, 'primary mini'));

    const phase = (m) => ({ P1: 0, P2: 1, P3: 2 }[m.block.phase] ?? 3);
    const priority = ({ block }) => ({ control: 0, power: 1, protect: 2, analog: 3 })[block.group] ?? 4;
    const pending = modules.filter((m) => m.tier === 'pending').sort((l, r) => phase(l) - phase(r) || priority(l) - priority(r));
    for (const { block: b } of pending.slice(0, 2)) {
      const title = b.phase ? '🧩 按序攻克模块（' + b.phase + '）· ' + b.name : '🧩 攻克空白模块 · ' + b.name;
      const detail = b.summary || (b.signals.length ? '关联信号：' + b.signals.join(' · ') : '依据顶层架构边界开展电路与参数预算设计');
      add(title, detail + (b.targets ? '\n定量配额：' + b.targets : ''), btn('relayDesignModule', '开始设计 →', b.id, 'primary mini'));
    }
    if (!a) {
      const count = state.cards.filter((c) => c.state === 'draft' && !c.stale && isSpecBaselineCard(c)).length;
      if (count >= 3) add('📐 先批量验核待核规格标尺',
        `当前有 ${count} 条待核规格与硬边界，一键批量查重采纳后可自动随附至后续每轮 AI 设计。`,
        btn('pendingSpecs', '去批量验核 →', '', 'secondary mini'));
    } else if (!reviewData.items.length && !reviewData.sandboxes?.length &&
        (covered || state.cards.some((c) => !isRefInventoryCard(c) && isProjectExperience(c) && c.state !== 'retired'))) {
      add('🔬 建立首份电路参数 / 波形验证沙盒稿',
        '已完成架构与模块方案推导，可将关键器件参数或 Spectre 仿真 CSV 录入图纸沙盒留证对比。',
        btn('relayFirstSandbox', '新建验证沙盒 →', '', 'secondary mini'));
    }
    // New, fully covered and read-only projects still have useful review actions.
    if (cards.length < 2 && a) add('核对项目架构 V' + a.rev, a.title || '核对片内模块划分与信号流向。',
      btn('nav', '查看项目架构 →', 'arch', 'secondary mini'));
    if (cards.length < 2) add('复核目标与规格', `按目标 R${state.project.rev} 核对现行电气指标、适用工况和设计硬边界。`,
      btn('nav', '核对规格 →', 'specs', 'secondary mini'));
    if (cards.length < 2) add('查阅项目资料', '回顾历次作业与交付依据，核对尚待确认的设计结论。',
      btn('nav', '查看 AI 作业 →', 'runs', 'secondary mini'));
    return `<div class="row cockpit-subhead"><h3 id="relaysTitle">建议下一步推进</h3><small class="muted">一键带入边界与依据</small></div>
      <div class="relay-list">${cards.join('')}</div>`;
  }
  function renderCockpit(previous = captureArchDiagram($('moduleCoverageMap'))) {
    const a = cockpitArchitecture();
    const owners = moduleOwners(a);
    const modules = (a?.topology?.blocks || []).map((block) => matchModuleProgress(block, { architecture: a, owners }));
    const covered = modules.filter((m) => ['designed', 'verified', 'accepted'].includes(m.tier)).length;
    const map = $('moduleCoverageMap');
    const diagram = cockpitSignalFlowOpen && !a?.loadingDiagram && (modules.length || a?.topology?.pins?.length)
      ? archDiagramView(a, previous) : null;
    const eligible = a && !a.detail?.localOnly ? completedArchModules(a, reconciliationCards(), owners).length : 0;
    map.innerHTML = sharedArchBanner(a?.detail || a) + moduleCoverageMap(a, modules, eligible, diagram);
    diagram?.mount(map);
    updatePolledHtml($('runMilestones'), runMilestones());
    updatePolledHtml($('nextStepRelays'), buildRelayCards(a, modules, covered));
  }
  function openCockpitModule(id, inspect = false) {
    const a = cockpitArchitecture(), block = a?.topology?.blocks.find((b) => b.id === id);
    if (!block) return tell('架构已变化，请重新选择模块。');
    if (!inspect) {
      const { tier, matchedRun, materialId, cardId } = matchModuleProgress(block, { architecture: a });
      if (tier === 'pending' && !projectReadOnly()) return startArchTask('designArchModule', a, block);
      if (materialId && typeof openReview === 'function') return openReview(materialId);
      if (matchedRun) return openRun(matchedRun.id);
      if (cardId && typeof openCard === 'function') return openCard(cardId);
    }
    nav('arch', { archRev: String(a.rev) });
    if ($('archPage')) $('archPage').pendingBlock = id;
  }
  function reusablePersonalRevs(r) {
    const revs = new Map();
    if (!pmic || !project() || (r.projectId && r.projectId !== project())) return revs;
    // Only explicit, revision-bound picks can follow a run within this project.
    for (const ref of r.steps.flatMap((s) => s.coreRefs || [])) {
      if (!Number.isInteger(ref.rev)) continue;
      const c = card(ref.id);
      if (c?.state === 'active' && !c.stale && cardLibrary(c) === 'personal' && ref.rev === c.rev)
        revs.set(c.id, String(c.rev));
    }
    return revs;
  }
  function runBasisIds(r, personalRevs = reusablePersonalRevs(r)) {
    if (!pmic) return [...new Set(r.steps.flatMap((s) => [...s.coreRefs, ...(s.coreDynamicRefs || [])].map((ref) => ref.id)))];
    // Keep explicit picks, including matching personal revisions, ahead of retrieved project cards.
    const refId = (ref) => ref.id || ref;
    const picks = [...(r.include || []), ...r.steps.flatMap((s) => s.coreRefs || [])].map(refId)
      .filter((id) => personalRevs?.has(id) || cardLibrary(card(id)) === 'project');
    const hits = r.steps.flatMap((s) => s.coreDynamicRefs || []).map(refId).filter((id) => {
      const c = card(id);
      return c && isProjectExperience(c);
    });
    return [...new Set([...picks, ...hits])];
  }
  function reusableBasis(ids) {
    const active = ids.filter((id) => {
      const c = card(id);
      return c?.state === 'active' && !c.stale && (!pmic || !fixedBasis(c));
    });
    return pmic ? active.slice(0, 64) : active;
  }
  function reusableRunBasis(r, withNotes = false) {
    const personalIncludeRevs = reusablePersonalRevs(r);
    const ids = runBasisIds(r, personalIncludeRevs);
    const include = reusableBasis(ids);
    const basis = { include };
    if (pmic) {
      if (r.coreArchRev) {
        basis.sourceArchRev = r.coreArchRev;
        if (r.coreBlockId) basis.sourceBlockId = r.coreBlockId;
      }
      const drill = r.sourceDrill || r.coreSourceDrill;
      if (drill) basis.sourceDrill = { ...drill };
      for (const id of personalIncludeRevs.keys()) if (!include.includes(id)) personalIncludeRevs.delete(id);
      basis.personalIncludeRevs = personalIncludeRevs;
    }
    if (withNotes) basis.notes = ids.filter(
      (id) => card(id)?.state === 'draft' && card(id).origin === 'human' && !card(id).stale,
    );
    return basis;
  }
  function relaySources(r, tier) {
    const versions = state.architectures || [];
    const arch = r.coreArchRev ? versions.find((a) => Number(a.rev) === Number(r.coreArchRev)) : versions[0];
    const source = r.coreArchRev ? { sourceArchRev: r.coreArchRev } : {};
    if (tier === 'system') return source;
    const normalize = (value) => String(value || '').normalize('NFKC').trim().toLowerCase();
    const text = normalize(r.nextStep);
    const explicit = text.match(/[「“《]([^」”》\n]+)[」”》]/)?.[1] ||
      text.match(/(?:模块名?|module(?:name)?)\s*[:=]\s*([^\n,。;]+)/)?.[1];
    const target = explicit || text.split(/(?:转向|转到|切换到|切换至|改为)/).at(-1);
    const names = (arch?.topology?.blocks || arch?.blocks || []).flatMap((block) => {
      const name = normalize(block.name);
      return [name, name.replace(/\([^)]*\)/g, '').trim(), ...(name.match(/\([a-z][\w-]+\)/g) || [])
        .map((s) => s.slice(1, -1))].filter(Boolean).map((term) => ({ block, term }));
    });
    // Prefer the most specific whole name, and never bind EA inside another identifier.
    const hits = names.filter(({ term }) => {
      for (let i = target.indexOf(term); i !== -1; i = target.indexOf(term, i + 1)) {
        if (/^[a-z0-9]/.test(term) && /[a-z0-9]/.test(target.charAt(i - 1))) continue;
        if (/[a-z0-9]$/.test(term) && /[a-z0-9]/.test(target.charAt(i + term.length))) continue;
        return true;
      }
      return false;
    }).sort((a, b) => b.term.length - a.term.length);
    const hit = hits[0];
    if (hit && !hits.some((h) => h.block.id !== hit.block.id && (hit.term === h.term || !hit.term.includes(h.term)))) {
      return { sourceArchRev: arch.rev, sourceBlockId: hit.block.id };
    }
    const namedModule = /[\p{L}\d]+\s*模块/u.test(text.replace(/(?:当前|本|该|原|此|同一|小|子)模块/g, ''));
    if (!hit && !explicit && !namedModule &&
        r.coreArchRev && r.coreBlockId) source.sourceBlockId = r.coreBlockId;
    return source;
  }
  function relayNextStep(id) {
    const r = state.runs[0];
    if (r?.id !== id || !r.nextStep) return tell('最近一轮作业已更新，请重新选择。');
    const level = r.nextStep.match(/L([123])\b/i)?.[1];
    const tier = level ? ['system', 'module', 'subblock_opt'][level - 1] :
      /小模块|子支路|优化|微调|竞标|多方案|优中选优|参数扫描|调优|subblock_opt/i.test(r.nextStep) ? 'subblock_opt' :
      /架构|系统级|系统规划|顶层|框图|模块划分|system/i.test(r.nextStep) ? 'system' : 'module';
    const basis = reusableRunBasis(r);
    delete basis.sourceBlockId;
    const nextSources = relaySources(r, tier);
    return startFlow({ ...defaultTask('design'), ...pmicContextualSubtasks(tier, r.nextStep),
      maturityStage: r.decisionDesk?.recommendedNextStage || maturityOf(r) || 'm1',
      deliveryTarget: inferDeliveryTarget({ flow: 'design', taskTier: tier }),
      basis: r.steps[0]?.coreBasis || '', ...basis, ...nextSources,
      task: `接续上一轮「${milestoneTitle(r)}」的下一步建议：\n${r.nextStep}` });
  }
  function renderWork(previousDiagram) {
    if (pmic) $('liveRunPanel').hidden = !activeRuns().length;
    $('runNow').innerHTML = pmic && $('liveRunPanel').hidden ? '' : agentGroups();
    if (pmic) {
      renderCockpit(previousDiagram);
      updatePolledHtml($('lifecycleStrip'), lifecycleStrip());
      const latest = state.architectures?.[0];
      $('archOutput').innerHTML = latest
        ? `<strong>项目架构 V${h(latest.rev)} · ${h(latest.title)}</strong>${btn('nav', '查看项目架构 →', 'arch', 'plain mini')}`
        : '<span class="muted">尚无项目架构稿</span>' + btn('newArchFlow', '发起系统架构规划 →', '', 'plain mini');
    }
    $('newKnowledge').innerHTML = newKnowledge();
    if (!pmic) $('recentNotes').innerHTML = recentNotes();
    renderChanges();
  }
  function cockpitOverview() {
    const binding = state.projectCadence;
    const context = [binding?.lib, state.projectProfile?.topCell || binding?.topCell || binding?.cell, binding?.view].filter(Boolean).join(' / ');
    return `${context ? `<div class="cadence-context"><span>Cadence · 当前模块</span><b>${h(context)}</b>
      ${binding?.lib ? btn('checkCadenceUpdates', '🔄 检测库变更', '', 'plain mini') : ''}</div>` : ''}
      <nav class="pmic-lifecycle-strip" id="lifecycleStrip" aria-label="芯片正向研发进度总览"></nav>
      <div class="pmic-cockpit-grid">
        <div class="stack cockpit-col" id="cockpitLeft">
          <section id="liveRunPanel" class="panel strong" hidden>
            <div class="dash-heading"><h2>正在执行的 AI 作业</h2></div><div id="runNow"></div>
          </section>
          <section class="panel cockpit-map-panel" id="moduleCoverageMap" aria-labelledby="coverageTitle"></section>
          <section class="panel cockpit-milestones-panel" id="runMilestones" aria-labelledby="milestonesTitle"></section>
        </div>
        <section class="panel cockpit-action-panel" id="agentBoard" aria-labelledby="agentTitle">
          <div class="dash-heading"><h2 id="agentTitle">待办与下一步推进</h2>
            <div class="cockpit-actions">${btn('openCutIn', '⚡ 已有项目切入与接手', '', 'secondary mini pa-cut-in')}
            ${btn('knowledge', '依据与变更影响', 'evolution', 'plain mini')}${btn('newFlow', '＋ 发起 AI 设计 / 复核', '', 'primary')}</div></div>
          <section id="inbox" class="cockpit-inbox" aria-labelledby="inboxTitle">
            <div class="row cockpit-subhead"><h3 id="inboxTitle">待你处理</h3><span class="chip" id="inboxCount" aria-live="polite"></span><small class="muted cockpit-unit">组待办</small></div>
            <div class="inbox-list" id="inboxList"><div id="choiceSpot"></div><div id="inboxRows"></div></div>
            <button id="inboxMore" class="plain" data-do="inboxMore" aria-controls="inboxList" aria-expanded="false" hidden></button>
          </section>
          <section id="nextStepRelays" class="cockpit-relays" aria-labelledby="relaysTitle"></section>
        </section>
      </div>`;
  }
  function overview() {
    return `<div class="dashboard">
      ${pmic ? cockpitOverview() : `
      <section id="inbox" aria-labelledby="inboxTitle" hidden>
        <div class="dash-heading"><h2 id="inboxTitle">待你处理</h2><span class="chip warn" id="inboxCount" aria-live="polite"></span>
          <small>按紧急程度排序 ↓</small></div>
        <div class="inbox-list" id="inboxList"><div id="choiceSpot"></div><div id="inboxRows"></div></div>
        <button id="inboxMore" class="plain" data-do="inboxMore" aria-controls="inboxList" aria-expanded="false" hidden></button>
      </section>
      <section id="agentBoard" aria-labelledby="agentTitle">
        <div class="dash-heading"><h2 id="agentTitle">AI 工作面板</h2>
          ${btn('knowledge', '设计演进', 'evolution', 'plain mini')}${btn('newFlow', '＋ 新一轮工作', '', 'primary')}</div>
        <div id="runNow"></div>
      </section>`}
      <section id="outputs" aria-labelledby="outputsTitle">
        <div class="dash-heading"><h2 id="outputsTitle">${pmic ? '最近工程变更' : '本轮产出'}</h2></div>
        <div class="output-columns">
          ${pmic ? `<section class="output-box arch-output"><h3>${icon('arch')}项目架构</h3><div id="archOutput" class="row"></div></section>` : ''}
          <section class="output-box"><h3>${icon('review')}图纸改动</h3><div id="changeSpot"></div></section>
          <section class="output-box"><h3>${icon('memory')}${pmic ? '最近模块经验' : 'AI 新提取的知识'}</h3><div id="newKnowledge"></div></section>
        </div>
        ${pmic ? '' : '<div id="recentNotes"></div>'}
      </section>
      ${quick()}
    </div>`;
  }
  const proposalTitle = (p) => p.card?.title || p.targetCode || '项目知识提案';
  const proposalDecisions = {
    approve: '批准结合入库并同步全员', needs_detail: '通知上传者补充细节', decline: '暂不采纳',
  };
  const decisionLabel = (p, decision) => p.op === 'retire' && decision === 'approve'
    ? '批准撤回并同步全员' : proposalDecisions[decision];
  const proposalResult = (result) => result.state === 'needs_detail'
    ? 'AI 查重发现与现有项目知识存在冲突或缺口，已转为待补充细节，请核对提示补充工况。'
    : '已通过初步查重并提交负责人确认，核准后自动全员同步。';
  function pendingKnowledge() {
    const room = state.collab;
    if (!room?.enabled || projectReadOnly()) return [];
    return team.pendingKnowledge?.(room) ?? (room.cardProposals || []).filter((p) =>
      (p.state === 'needs_detail' && p.fromMemberId === room.memberId) || (p.state === 'pending' && canApproveKnowledge()));
  }
  const verdictLabels = { clean: '查重通过', clear: '查重通过', merge: '建议融合', duplicate: '疑似重复',
    conflict: '存在冲突', needs_detail: '需补充细节' };
  function auditQuestions(a) {
    const conflicts = a.conflicts || [];
    const rows = [...conflicts, ...(a.related || [])].map((item) =>
      [item.code || card(item.id)?.code, item.title, item.issue || item.why, item.requiredDetail].filter(Boolean).join(' · '));
    const questions = (a.questions || []).filter((q) => !conflicts.some((item) =>
      item.requiredDetail && q.includes(item.code) && q.includes(item.issue) && q.includes(item.requiredDetail)));
    const list = [...new Set([a.issue, ...rows, ...questions].filter(Boolean))];
    return list.length ? '<ul>' + list.map((text) => '<li>' + h(text) + '</li>').join('') + '</ul>' : '';
  }
  function proposalPage(p) {
    const candidate = (p?.op === 'retire' || !p?.card?.kind) ? card(p?.targetId) : p.card;
    return pmic && candidate && isSpecBaselineCard(candidate) ? 'specs' : 'memory';
  }
  function proposalPanel(section) {
    if (!state.collab?.enabled) return '';
    const open = (state.collab.cardProposals || []).filter((p) =>
      ['needs_detail', 'pending'].includes(p.state) && (!pmic || proposalPage(p) === section));
    if (!open.length) return '';
    const mine = new Set(pendingKnowledge().filter((p) => !pmic || proposalPage(p) === section).map((p) => p.id));
    const tiles = open.map((p) => {
      const a = p.audit || {}, detail = p.state === 'needs_detail', key = 'knowledge-proposal:' + p.id;
      const target = p.targetCode || card(p.targetId)?.code || a.combined?.targetCode;
      const latest = (p.comments || []).findLast((c) => c.decision === 'needs_detail')?.note;
      const op = { create: '新建', merge: '融合', revise: '修订', retire: '撤回' }[p.op];
      const buttons = !mine.has(p.id) ? '' : detail
        ? btn('teamProposalSupplement', '补充细节并重新核验', p.id, 'primary mini')
        : Object.keys(proposalDecisions).map((decision) => btn('teamProposalDecide', decisionLabel(p, decision), p.id,
          decision === 'approve' ? 'primary mini' : 'ghost mini', 'data-decision="' + decision + '"')).join('');
      return `<article class="tile stack compact" tabindex="-1" data-proposal="${h(p.id)}">
        <div class="cardline">${tag(op || '提报', 'info')}<small>${h(p.fromName)} · ${h(smallDate(p.updatedAt || p.at))}</small>
        ${target ? tag('目标 ' + target + (p.baseRev ? ' · R' + p.baseRev : '')) : ''}</div>
        ${clamp(proposalTitle(p), key, 2, 'h3', '')}
        ${p.card?.body ? clamp(p.card.body, key + ':body', 3) : ''}
        ${p.card?.scope ? clamp(p.card.scope, key + ':scope', 2, 'div', 'wrap', '适用范围') : ''}
        ${p.reason ? clamp(p.reason, key + ':reason', 2, 'div', 'wrap', '提报原因') : ''}
        <div class="hint ${detail ? 'attn' : ''}">
          <b>${detail ? (mine.has(p.id) ? '需你补充细节（与现有项目知识存在冲突或缺口）' : '等待上传者补充细节') : '待负责人确认'}</b>
          ${a.verdict ? '<div>AI 查重 · ' + h(verdictLabels[a.verdict] || a.verdict) + '</div>' : ''}
          ${h(a.summary)}${auditQuestions(a)}${detail && latest ? '<p>负责人追问 · ' + h(latest) + '</p>' : ''}
        </div>${buttons ? '<div class="buttonbar">' + buttons + '</div>' : ''}</article>`;
    });
    return `<section class="panel proposal-panel"><div class="panel-head"><h2>${section === 'specs' ? '规格与边界' : '项目知识'}查重与同步待办</h2>
      ${tag('待我处理 ' + mine.size, mine.size ? 'warn' : '')}</div><div class="cv-list">${tiles.join('')}</div></section>`;
  }
  // An older room client has no proposal handlers. Keep inbox links and decisions usable with the new API.
  function proposalAction(k, id, b) {
    if (k === 'teamProposalFocus') {
      const dest = proposalPage(pendingKnowledge().find((p) => p.id === id));
      if (pmic && dest === 'memory') libraryFilter = 'project';
      nav(dest);
      if (page !== dest || viewing || drawer || !$('reviewPage').hidden || ingestingOrCreating()) return false;
      const row = document.querySelector('[data-proposal="' + CSS.escape(id) + '"]');
      if (!row) return tell('提案状态已变化，请核对最新待办。');
      row.focus({ preventScroll: true });
      row.scrollIntoView({ block: 'center' });
      return true;
    }
    const current = () => pendingKnowledge().find((p) => p.id === id);
    const p = current(), decision = b.dataset.decision, supplement = k === 'teamProposalSupplement';
    if (!p || supplement !== (p.state === 'needs_detail')) throw Error('提案状态已变化，请核对最新待办。');
    const label = supplement ? '补充细节并重新核验' : decisionLabel(p, decision);
    modal(label, note(proposalTitle(p)) + auditQuestions(p.audit || {}) +
      (supplement && p.card ? field('适用条件与例外', 'scope', p.card.scope, 2000, '补充工况与适用范围', 3) : '') +
      field(supplement ? '补充说明' : '审批意见', 'note', '', 1000, '', 3, decision !== 'approve'),
    label, async (fd, f) => {
      const live = current(), message = fd.get('note').trim();
      if (!live || live.state !== p.state || live.updatedAt !== p.updatedAt) throw Error('提案已变化，请重新核对。');
      if (decision !== 'approve' && !message) throw Error('请填写具体说明。');
      const command = supplement ? { action: 'supplementCardProposal', id, note: message }
        : { action: 'decideCardProposal', id, decision, note: message };
      if (p.lastEventId) command.expectedLastEventId = p.lastEventId;
      if (p.op !== 'retire' && p.card) {
        if (supplement) Object.assign(command, { card: { ...p.card, scope: fd.get('scope') }, op: p.op,
          targetId: p.targetId || '', baseRev: p.baseRev || 0 });
        else if (decision === 'approve') {
          command.mergedCard = p.card;
          if (p.targetId) Object.assign(command, { mergeTargetId: p.targetId, mergeTargetRev: p.baseRev });
        }
      }
      const result = await mutation(command, (f.dataset.rid ||= uid()));
      close();
      await refresh(project(), true);
      toast(supplement ? proposalResult(result) : '已提交处理意见。');
    }, false, { dockable: true, quoteTarget: 'note' });
  }
  function resetSpecFilters(status = 'all') {
    specSearch = '';
    specKind = '';
    specFilter = status;
    specLimit = 32;
    clearTimeout(specSearchTimer);
  }
  const specCategories = { rule: '硬边界规则', target: '定量电气规格', question: '立项待拍板' };
  function specOverviewPanel() {
    const specs = state.cards.filter((c) => isSpecBaselineCard(c) && c.state !== 'retired');
    const active = specs.filter((c) => matchesStatus(c, 'active')).length;
    const stale = specs.filter((c) => matchesStatus(c, 'stale'));
    const drafts = specs.filter((c) => matchesStatus(c, 'draft')).length;
    return `<section class="panel spec-overview">
      <div class="panel-head"><h2>规格基线概览</h2><div class="cardline">
        ${tag('现行 ' + active, 'ok')}${tag('待核 ' + drafts, drafts ? 'warn' : '')}${tag('需复查 ' + stale.length, stale.length ? 'warn' : '')}
      </div></div>
      <div class="spec-counts" title="未撤回的规格与边界">${Object.entries(specCategories).map(([kind, label]) =>
        `<span>${label} <b>${specs.filter((c) => c.kind === kind).length}</b></span>`).join('')}</div>
      ${stale.length ? `<div class="spec-rechecks">${stale.slice(0, 4).map((c) =>
        `<div class="spec-recheck">${tag('需复查', 'warn')}${titleLink('card', c.title, c.id, 'attention', false)}</div>`).join('')}</div>` : ''}
      ${stale.length > 4 || drafts ? `<div class="buttonbar">
        ${stale.length > 4 ? btn('staleSpecs', '查看全部 ' + stale.length + ' 条需复查规格', '', 'plain mini') : ''}
        ${pendingSpecLink(drafts)}</div>` : ''}
        <p class="subtext">规格指标与硬边界规则核实生效后，每轮 AI 设计与复核都会带入。规格仅用于本项目，通用边界可打开后提炼至知识库。</p>
    </section>`;
  }
  const specToggleLabel = () => expandAllSpecs ? '叠放收起' : '展开全部';
  const specGoalLabel = () => (canEditGoal() ? '修订项目目标 · R' : '查看共同目标 · R') + state.project.rev;
  // Only emit known HTML elements. Never evaluate HTML, Markdown links or diagram code from a report.
  function archInline(text) {
    return h(text).replace(/`([^`\n]+)`|\*\*([^*\n]+)\*\*/g, (_, code, bold) =>
      code === undefined ? '<strong>' + bold + '</strong>' : '<code>' + code + '</code>');
  }
  function archCells(line) {
    return line.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map((s) => s.trim().replace(/\\\|/g, '|'));
  }
  const designModuleLabel = '🚀 按此模块边界发起子模块设计';
  function stepCardPreview(contents) {
    let cards;
    try { cards = JSON.parse(contents); }
    catch { return ''; }
    if (!Array.isArray(cards) || cards.some((c) => !c || typeof c.title !== 'string' || typeof c.body !== 'string' ||
        (c.kind != null && typeof c.kind !== 'string') || (c.scope != null && typeof c.scope !== 'string'))) return '';
    if (!cards.length) return '<div class="pmic-cards-preview muted">本轮未新增通用知识卡</div>';
    return `<section class="pmic-cards-preview"><strong>拟沉淀候选经验卡 · ${cards.length} 张</strong>
      ${cards.map((c) => `<details><summary>${tag(Object.hasOwn(kinds, c.kind) ? kinds[c.kind] : c.kind || '待核', 'info')}
        ${h(c.title)}<small>适用范围 · ${h(c.scope || '待核实')}</small></summary>
        <p class="wrap">${h(c.body)}</p></details>`).join('')}</section>`;
  }
  function renderArchMarkdown(markdown, interactive = true, { step = false, topology = null } = {}) {
    const matchModule = interactive && pmic && topology?.blocks?.length ? archSectionMatcher(topology) : null;
    const systemChapterRe = /^(?:系统(?:定位|(?:总体)?架构|总览|行为级|误差预算)|主路线|架构路线|(?:全局)?四本.*总账|接口(?:与信号)?总表|(?:全芯片|片内)模块(?:划分|职责|总览)|关键(?:工作模式|参数预算与工作模态)|工艺与核心器件|参考设计模块复用|风险(?:边界|与待验证)|待(?:仿真)?验证(?:项|风险)|挂账(?:假设|清单)|典型应用)/;
    const lines = String(markdown || '').replace(/\r\n?/g, '\n').split('\n');
    const html = [], headings = [], sections = [], source = [];
    const fence = /^\s*(`{3,}|~{3,})(.*)$/;
    let paragraph = [];
    function flush() {
      if (paragraph.length) html.push('<p>' + paragraph.map(archInline).join('<br>') + '</p>');
      paragraph = [];
    }
    for (let i = 0; i < lines.length;) {
      const line = lines[i], code = line.match(fence), title = line.match(/^\s*(#{1,4})\s+(.+)$/);
      if (code) {
        flush();
        const start = i++, end = new RegExp('^\\s*' + code[1][0] + '{' + code[1].length + ',}\\s*$');
        while (i < lines.length && !end.test(lines[i])) i++;
        const contents = lines.slice(start + 1, i).join('\n');
        if (i < lines.length) i++;
        if (step) {
          const lang = code[2].trim().split(/\s+/, 1)[0];
          const pre = '<pre class="word"><code>' + h(contents) + '</code></pre>';
          const preview = /^aw-cards$/i.test(lang) && stepCardPreview(contents);
          html.push(preview || (/^aw-(verdict|topology|cards|calc)$/i.test(lang) ?
            `<details class="pmic-machine-fence"><summary>结构化数据块（${h(lang)}）</summary>${pre}</details>` : pre));
        } else if (!/^aw-topology\b/i.test(code[2].trim())) {
          source.push(...lines.slice(start, i));
          html.push('<pre class="word"><code>' + h(contents) + '</code></pre>');
        }
        continue;
      }
      if (title) {
        flush();
        const level = title[1].length, id = 'arch-heading-' + headings.length;
        const label = title[2].replace(/\s+#+\s*$/, '').trim();
        if (step) {
          const depth = Math.min(4, level + 1);
          html.push(`<h${depth}>${archInline(label)}</h${depth}>`);
          i++;
          continue;
        }
        headings.push({ id, level, label });
        let action = '';
        if (level <= 2 && sections.length) sections.at(-1).end ??= source.length;
        if (level === 2) {
          const name = pmic && interactive && archSectionName(label.replace(/[*`]/g, ''));
          const systemChapter = name && systemChapterRe.test(name);
          const target = systemChapter && matchModule?.(name);
          const canDesignSection = pmic && (!systemChapter || (target?.match && target.score >= 3));
          if (interactive) action = btn('distillArchSection', '提炼本章为知识卡', sections.length, 'plain mini') +
            (canDesignSection ? btn('designArchSection', designModuleLabel, sections.length, 'mini secondary') : '');
          sections.push({ start: source.length });
        }
        html.push(`<h${level} class="arch-section" id="${id}"><span>${archInline(label)}</span>${action}</h${level}>`);
        source.push(lines[i++]);
        continue;
      }
      if (line.includes('|') && lines[i + 1]?.includes('|')) {
        const headers = archCells(line), rules = archCells(lines[i + 1]);
        if (rules.length === headers.length && rules.every((s) => /^:?-+:?$/.test(s))) {
          flush();
          const row = (cells, cell) => '<tr>' + cells.slice(0, headers.length).map((value) =>
            `<${cell}>${archInline(value)}</${cell}>`).join('') + '</tr>';
          source.push(lines[i++], lines[i++]);
          html.push(step ? '<div class="audit-wrap" tabindex="0"><table><thead>' :
            '<div class="audit-wrap" tabindex="0" role="region" aria-label="架构表格"><table><thead>',
            row(headers, 'th'), '</thead><tbody>');
          while (lines[i]?.includes('|') && !fence.test(lines[i]) && !/^\s*#{1,4}\s/.test(lines[i])) {
            html.push(row(archCells(lines[i]), 'td'));
            source.push(lines[i++]);
          }
          html.push('</tbody></table></div>');
          continue;
        }
      }
      const list = /^\s*[-*+]\s+/.test(line) ? 'ul' : /^\s*\d+[.)]\s+/.test(line) ? 'ol' : '';
      if (list || /^\s*>/.test(line)) {
        flush();
        const type = list || 'blockquote';
        const prefix = !list ? /^\s*>\s?/ : list === 'ul' ? /^\s*[-*+]\s+/ : /^\s*\d+[.)]\s+/;
        html.push('<' + type + '>');
        while (i < lines.length && prefix.test(lines[i])) {
          const text = archInline(lines[i].replace(prefix, ''));
          html.push(list ? '<li>' + text + '</li>' : '<p>' + text + '</p>');
          source.push(lines[i++]);
        }
        html.push('</' + type + '>');
        continue;
      }
      if (line.trim()) paragraph.push(line.trim());
      else flush();
      source.push(lines[i++]);
    }
    flush();
    if (step) return html.join('');
    const toc = headings.map(({ id, level, label }) =>
      `<a href="#${id}" data-level="${level}">${archInline(label)}</a>`).join('');
    return {
      markdown: source.join('\n'),
      sections: sections.map(({ start, end }) => source.slice(start, end).join('\n').trim()),
      html: `<div class="arch-reader">
        <nav class="arch-toc" aria-label="章节目录"><h2>章节目录</h2>${toc || '<small class="muted">正文未分章</small>'}</nav>
        <article class="arch-document">${html.join('')}</article></div>`,
    };
  }

  let archRequest = 0, selectedArchRev = '', archDraftCount = 0;
  const archStatuses = {
    verified: '已复核架构', needs_verify: '含待仿真验证项', needs_decision: '含待拍板取舍', manual: '人工修订版',
  };
  function archPage() {
    return '<div id="archPage" class="stack" aria-busy="true">' + note('正在读取项目架构…') + '</div>';
  }
  function openSignalFlowModal({ basis = '', drawingId = '', brief = '', scope = 'system',
    moduleId = '', moduleName = '', sysArchRev = 0 } = {}) {
    if (!pmic || ingestingOrCreating() || ($('panel').open && !discardPanel())) return;
    if (!project()) return tell('请先建立或选择项目，再生成信号流图。');
    if (projectReadOnly()) return tell(readOnlyHint);
    const sources = [
      ...reviewData.items.filter((d) => d.hasGeometry && (d.isCurrent || d.state !== 'approved' ||
        d.id === drawingId || referenceKey(d) === basis)).map((d) => ({
        key: referenceKey(d), id: d.id, label: `图纸 · ${d.subject} · ${d.title} · V${d.major} r${d.rev}${d.state === 'approved' && !d.isCurrent ? '（历史）' : ''}`,
      })),
      ...(reviewData.sandboxes || []).filter((s) => s.hasGeometry).map((s) => ({
        key: sandboxKey(s), id: s.id, label: `沙盒 · ${s.subject} · ${s.title} · r${s.rev}`,
      })),
    ];
    if (drawingId) basis = sources.find((s) => s.id === drawingId)?.key;
    else if (basis === 'drawing') basis = sources[0]?.key;
    if (basis == null || (basis && !['auto', 'brief', 'cadence'].includes(basis) && !sources.some((s) => s.key === basis)))
      return tell('图纸或沙盒已变化，请重新选择。');
    const { lib, cell } = state.projectCadence || {};
    const context = lib && cell ? tag(`当前绑定模块：${lib} / ${cell}`, 'info') : '';
    const fallback = ['brief', 'cadence'].includes(basis) ? basis : '';
    const scoped = scope === 'module';
    const form = modal(scoped ? `⚡ 快速生成「${moduleName || moduleId}」模块支路信号流图` : '⚡ 快速生成模块信号流图', `
      <div class="cardline"><span class="chip ok" data-signal-mode role="status">本机生成</span>${context}</div>
      <label class="form-group"><span>从已上传原理图 / 版图 JSON 提取端口与模块连接</span>
        <select name="basis">
          ${option('', '不指定图纸 · 按简述、绑定模块或项目规格生成', basis)}
          ${sources.map((s) => option(s.key, s.label, basis)).join('')}
        </select></label>
      <label class="check"><input type="checkbox" name="useModelAdvice"${basis && basis !== 'auto' ? ' disabled' : ''}>
        <span>可选：调用顾问模型补充缺失连线建议（仅发送脱敏模块名与简述，不传图纸与本人知识）</span></label>
      <small class="muted">选用图纸或沙盒时，提取全程在本机完成。</small>
      ${field('模块与信号流简述（可选）', 'brief', brief, 6000,
        '例如：VIN, VREF -> 误差放大器 EA -> PWM 比较与逻辑 -> 死区驱动 -> 同步功率级 -> SW；FB -> EA；OCP/UVLO -> 保护仲裁 -> 逻辑（留空则直接按所选图纸或当前模块规格自动提取）', 5)}
      ${note(scoped ? '保存至本模块独立架构（不新增顶层系统架构版次）' :
        '生成的信号流框图将存为新的项目架构版本。请对照原件复核模块、端口与连线。')}`,
    '生成信号流框图', async (fd, f) => {
      if (projectReadOnly()) throw Error(readOnlyHint);
      const current = guardUI(), pid = project(), brief = fd.get('brief').trim();
      const source = fd.get('basis') || fallback;
      const payload = { action: 'synthesizeSignalFlow', projectId: pid, requestId: (f.dataset.rid ||= uid()),
        ...(scoped ? { scope: 'module', moduleId, moduleName, sysArchRev } : {}),
        ...(source ? { basis: source } : {}), ...(brief ? { brief } : {}) };
      const advice = Boolean(fd.get('useModelAdvice')) && !source;
      const result = advice
        ? await post({ ...payload, useModelAdvice: true }, 120000) : await post(payload);
      if (!current()) return;
      if (scoped) {
        close();
        return refreshModuleArchitecture(result, moduleId, moduleName);
      }
      selectedArchRev = String(result.rev || '');
      archDraftCount = 0;
      const synced = await refresh(pid, true, true);
      if (!current()) return;
      close();
      if (page !== 'arch') nav('arch', { archRev: selectedArchRev });
      else if (!synced) initArch();
      else window.scrollTo(0, 0);
      const mode = !advice ? '' : result.executionMode === 'model_assisted' ? '本机提取 + 顾问模型补充 · ' :
        result.executionMode === 'local' ? '本机生成 · ' : '';
      toast(mode + '已生成模块与信号流框图（待对照原件复核）');
    });
    form.addEventListener('input', () => { delete form.dataset.rid; });
    form.addEventListener('change', () => {
      const { basis, useModelAdvice } = form.elements;
      useModelAdvice.disabled = Boolean(basis.value || fallback);
      if (useModelAdvice.disabled) useModelAdvice.checked = false;
      const status = form.querySelector('[data-signal-mode]');
      status.textContent = useModelAdvice.checked ? '本机提取 + 顾问模型补充' : '本机生成';
      status.className = useModelAdvice.checked ? 'chip info' : 'chip ok';
    });
    return form;
  }
  const moduleTask = /开展\s*「[^」\n]+」\s*(?:子模块设计|M[1-4]\b)/;
  function isModuleScopedRun(r) {
    return Boolean(pmic && r && !isArchRouteEval(r) && (['module', 'subblock_opt'].includes(r.taskTier) ||
      r.coreBlockId || r.sourceBlockId || moduleTask.test(r.task || '')));
  }
  function canPublishRunArch(r) {
    if (!pmic || !r || r.flow === 'distill' || !r.steps?.length) return false;
    const archEval = r.taskTier === 'subblock_opt' && (() => {
      const rows = r.subtasks || (r.steps || []).filter((s) => s.phase === 'work' && s.coreSubtask &&
        !['research', 'feasibility'].includes(s.worker));
      return rows.length > 0 && rows.every((s) => s.worker === 'architect');
    })();
    if (!archEval && (['module', 'subblock_opt'].includes(r.taskTier) || r.coreBlockId || r.sourceBlockId ||
        /开展\s*「[^」\n]+」\s*(?:子模块设计|M[1-4]\b)/.test(r.task || ''))) return false;
    if (r.deliveryTarget !== 'architecture' && r.taskTier !== 'system' &&
        (r.deliveryTarget || !r.steps.some((s) => s.worker === 'architect' || s.phase === 'architect'))) return false;
    // State snapshots carry only the delivered version. Older detail replies may only have history.
    const hasResult = (s) => s.resultVersion > 0 || s.history?.some((entry) => entry.kind === 'result');
    const ready = (s) => ['done', 'approved', 'review'].includes(s.state) ||
      (s.staleSource && ['failed', 'blocked', 'stopped'].includes(s.state));
    const final = r.steps.at(-1);
    if (hasResult(final)) {
      if (['queued', 'running', 'asking', 'waiting'].includes(final.state)) return false;
      if (['summary', 'manual'].includes(final.phase)) return Boolean(ready(final));
    }
    return r.steps.some((s) => ['work', 'research', 'architect', 'check'].includes(s.phase) && ready(s) && hasResult(s));
  }
  function sharedArchBanner(local) {
    const shared = state.collab?.sharedArchitecture;
    if (!pmic || !shared || projectReadOnly() || local?.loading || local?.loadingDiagram) return '';
    // Each workstation numbers its own versions. Compare the content, not the counters.
    if (local && shared.title === local.title && shared.markdown === local.markdown &&
        JSON.stringify(shared.topology?.pins || []) === JSON.stringify(local.topology?.pins || []) &&
        JSON.stringify(shared.openRisks || []) === JSON.stringify(local.openRisks || []) &&
        JSON.stringify(cleanArchTopology(shared.topology)) === JSON.stringify(cleanArchTopology(local.topology))) return '';
    return `<aside class="shared-arch-banner stack compact">
      <div class="row"><b>团队共享架构与信号流图 · V${h(shared.rev)} · ${h(shared.title)}</b>
        ${btn('adoptSharedArch', '📥 采纳团队共享信号流图', shared.at, 'secondary')}</div>
      <small>${h([shared.authorName, smallDate(shared.at)].filter(Boolean).join(' · '))}　采纳后另存为本地新版本，保留原稿，需复核。</small>
      <details><summary>查看团队版正文与待核项</summary>
        ${(shared.openRisks || []).map((risk) => note(risk, true)).join('')}
        <pre>${h(shared.markdown)}</pre></details>
    </aside>`;
  }
  function emptyArch() {
    const paused = state.runs.filter((r) => r.summaryPaused && r.pausedCheckId);
    const recent = state.runs.filter(canPublishRunArch).slice(0, 5);
    return `<header><h1>项目架构</h1><p class="subtext">芯片内部功能模块与信号流框图</p></header>
      ${sharedArchBanner(null)}
      <div class="arch-entry-grid">
      ${projectReadOnly() ? '' : `<section class="panel arch-start">
        <h2>⚡ 中途切入 · 从现有图纸/模块快速生成信号流图</h2>
        <p>从已上传的图纸、绑定的 Cadence 模块或简述提取端口与连接。本机生成，待对照原件复核。</p>
        ${btn('openSignalFlowModal', '快速生成信号流图', '', 'primary')}
      </section>`}
      <section class="panel arch-start">
        <h2>全芯片系统规划</h2>
        <p>先比选架构路线，或按已定路线分解四本系统总账，生成 Verilog-A 模型与个体模块设计任务书。按批次完成模块后，可用实算结果校准顶层架构。</p>
        ${projectReadOnly() ? note(readOnlyHint) : `<div class="buttonbar">
          ${btn('newArchEvalFlow', '🧭 多架构路线比选', '', 'secondary')}
          ${btn('newArchFlow', '＋ 发起全芯片系统架构规划', '', 'primary')}</div>`}
      </section></div>
      ${paused.map((r) => `<section class="hint attn stack">
        <h2>汇总已暂停 · ${h(short(r.task))}</h2>
        <div>继续汇总会使用本机模型额度。也可以直接汇入已有成果，保留待验证风险。</div>
        <div class="buttonbar">
          ${btn('releasePausedRun', r.deliveryTarget === 'cards' ? '直接继续汇总（原定产出：小型知识卡）' :
            r.deliveryTarget === 'analysis' ? '直接继续汇总（原定产出：专项分析）' : '直接继续汇总并生成项目架构稿', r.id, 'primary',
            `data-rev="${h(r.pausedCheckRev)}" data-check-id="${h(r.pausedCheckId)}"`)}
          ${canPublishRunArch(r) ? btn('publishRunArch', '将已完成岗位成果先汇入项目架构', r.id, 'secondary') : ''}
        </div></section>`).join('')}
      ${recent.length ? `<section class="panel"><h2>从近期运行导入</h2>
        <p class="subtext">直接使用已完成的岗位成果，无需重新派工。</p>
        ${recent.map((r) => `<div class="arch-run row">
          <div>${titleLink('run', r.task, r.id, 'arch')}
            <small class="muted">${h(flows[r.flow])} · ${h(smallDate(r.updated))}${r.stale ? ' · 基于目标 R' + h(r.goalRev) + '（导入后标为待按新版复查）' : ''}</small></div>
          ${btn('publishRunArch', '导入至「项目架构」', r.id, 'mini secondary')}
        </div>`).join('')}</section>` : ''}`;
  }
  function archChanges(a) {
    const changes = (a.updatedSpecs || []).map((s) => {
      const next = s.currentRev ? 'R' + s.currentRev : '缺失';
      const flag = s.state === 'retired' ? '（已撤回）' : s.stale ? '（需复查）' : s.state === 'draft' ? '（待核）' : '';
      return `${s.code || s.title} R${s.pinnedRev}→${next}${flag}`;
    });
    if (a.goalOutdated) changes.unshift(`目标 R${a.goalRev ?? '?'}→R${a.currentGoalRev ?? state.project.rev}`);
    return changes;
  }
  function archUpdateNotice(a) {
    const changes = archChanges(a);
    if (!changes.length) return '';
    return `<aside class="hint arch-spec-update">
      <div class="row"><b>依据有更新</b>${btn('refreshArchFromSpecs', '↻ 带入新版规格局部刷新架构', '', 'secondary mini')}
        ${btn('reevaluateAllArchs', '🏛 综合历版架构全量重评', String(a.rev), 'secondary mini')}</div>
      <div class="cardline">${changes.map((v) => tag(v, 'info')).join('')}</div>
      <small>局部刷新只复查受影响的模块和接口。全量重评会对照历版架构，两种方式均保留原版。待核、需复查或已撤回的条目不作为现行依据。</small>
    </aside>`;
  }
  function archSectionMatcher(topology) {
    const normalize = (text) => text.normalize('NFKC').trim().toLowerCase().replace(/\s+/g, ' ');
    const stem = moduleStem;
    const modules = cleanArchTopology(topology).blocks.map((block) => {
      const label = normalize(block.name);
      return { block, label, key: stem(label), ...moduleMatcher(block.name) };
    });
    // Use one heading → module mapping for both directions. Avoid links on ties.
    return (name) => {
      const title = normalize(archSectionName(name)), topic = stem(title);
      let match, best = 0;
      for (const { block, label, key, inExcerpt } of modules) {
        const score = label === title ? 4 : key && key === topic ? 3 :
          label.length > 1 && modulePhraseMatches(title, label) ? 2 :
          inExcerpt(title) || (topic.length > 1 && modulePhraseMatches(key, topic)) ? 1 : 0;
        if (score > best) { best = score; match = block; }
        else if (score === best) match = undefined;
      }
      return { match, score: best };
    };
  }
  function completedArchModules(a, reconcileCards = reconciliationCards(), owners = moduleOwners(a)) {
    if (a?.localOnly) return [];
    const options = { reconcileCards, restrictedJobs: restrictedJobIds(), architecture: a, owners };
    return cleanArchTopology(a?.topology).blocks.map((block) => matchModuleProgress(block, options))
      .filter((m) => ['designed', 'verified', 'accepted'].includes(m.tier));
  }
  function restrictedJobIds() {
    return new Set((state.runs || []).filter((r) => r.localOnly)
      .flatMap((r) => [r.id, ...(r.steps || []).map((s) => s.id)]).filter(Boolean));
  }
  function reconciliationCards() {
    const restricted = restrictedJobIds();
    return state.cards.filter((c) => c.projectId === project() && !restricted.has(c.sourceJob) && isProjectExperience(c) &&
      c.state === 'active' && !c.stale && !c.staleReasons?.length && !isRefInventoryCard(c) &&
      !c.tags?.includes('器件选型表') && !isLocalOnlyCard(c));
  }
  function splitReconciliationClauses(text) {
    if (!text) return [];
    // Preserve |Vos|, 1,000, V·℃ and leading list markers `2、` across all prose and table-cell separators.
    return String(text)
      .split(/[；;，｜。\n]+|(?<!\p{Nd}),|,(?!\p{Nd})|\s+[|·]\s+/u)
      .flatMap((seg) => seg.trim().split(/(?<!^\p{Nd}+)、+/u))
      .map((s) => s.trim())
      .filter(Boolean);
  }
  function isQuantitativeClause(clause) {
    if (!clause) return false;
    const proseWord = '(?:and|or|to|in|of|on|at|for|with|from|by|as|is|are|see|refer|note|notes|page|pages|pg|pp|fig|figure|table|eq|sec|section|chap|chapter|appendix|below|above)';
    const noUnitOrDigit = String.raw`(?!(?:\p{Nd}|\.\p{Nd}|\s*(?:[%°℃Ω□ℓ‰‱]|(?!(?:` + proseWord + String.raw`)\b)[A-Za-zµμ]|[×xX*]\s*10|毫|微|纳|皮|飞|千|兆|吉|伏|安|欧|赫|法|亨|瓦|秒|米|西|度|分贝|倍)))`;
    const cjkBoundary = String.raw`(?:(?<![\p{Script=Han}A-Za-z\p{Nd}_])|(?<=[详见参看考照依据按如与和及或在从至到同含]))`;
    const stripped = String(clause).normalize('NFKC')
      .replace(new RegExp(String.raw`^\s*(?:[(（]\p{Nd}+[)）]|\p{Nd}+[、.)）]|\p{Nd}+[．.])` + noUnitOrDigit + String.raw`\s*`, 'u'), ' ')
      .replace(/第\s*\p{Nd}+(?:\s*[-~～至到]\s*\p{Nd}+)?\s*(?:页|章|节|部分|部|条|款|项|点|步|阶段|轮|版|稿|行|列|段|篇|册|卷|号|组|批|次)/gu, ' ')
      .replace(new RegExp(cjkBoundary + String.raw`(?:附图|附表|附录|图表|公式|步骤|注释|文献|章节|页码|条目|编号|序号|图|表|注)\s*[(（\[]?\s*\p{Nd}+(?:[.、-]\p{Nd}+)*\s*[)）\]]?` + noUnitOrDigit, 'gu'), ' ')
      .replace(new RegExp(String.raw`(?:(?<=[详见参看考照依据按如与和及或])式|` + cjkBoundary + String.raw`式(?=\s*[(（\[]))\s*[(（\[]?\s*\p{Nd}+(?:[.、-]\p{Nd}+)*\s*[)）\]]?` + noUnitOrDigit, 'gu'), ' ')
      .replace(new RegExp(String.raw`(?:\b(?:see|refer\s+to)\s+)?\b(?:page|pg|pp|fig|figure|table|eq|sec\.|section|chap|chapter|appendix)\.?\s*[(\[]?\s*\p{Nd}+(?:\.\p{Nd}+)*\s*[)\]]?` + noUnitOrDigit, 'giu'), ' ')
      .replace(new RegExp(String.raw`\bnotes?\s*[(\[]?\s*\p{Nd}+\s*[)\]]?` + noUnitOrDigit, 'giu'), ' ')
      .replace(/(?<![A-Za-z\p{Nd}._])(?:[VvRr]\p{Nd}+|[KkMm]\p{Nd}{3,}|[Pp][1-3]|[Mm][1-4])(?![A-Za-z\p{Nd}._]|\s*[=≈<>≤≥])/gu, ' ');
    return /\p{Nd}/u.test(stripped);
  }
  function hasQuantitativeReading(text) {
    return splitReconciliationClauses(text).some(isQuantitativeClause);
  }
  function reconciliationMetricExtract(text, limit) {
    if (!text) return { excerpt: '', omitted: 0 };
    const clauses = splitReconciliationClauses(text);
    const readings = clauses.filter(isQuantitativeClause);
    if (limit < 1) return { excerpt: '', omitted: readings.length };
    if (text.length <= limit) return { excerpt: text, omitted: 0 };
    if (!readings.length) return { excerpt: short(text, limit - 1, limit - 1), omitted: 0 };
    let kept = '', keptCount = 0;
    for (let clause of readings) {
      const room = limit - kept.length - (kept ? 1 : 0);
      // Only trim synthetic repeated filler tokens; never strip real Chinese qualifiers or units off a reading.
      if (clause.length > room) {
        clause = clause.replace(/^(?:([\p{Script=Han}]{1,4})\1{3,}\s*)+|(?:\s*([\p{Script=Han}]{1,4})\2{3,})+$/gu, '');
      }
      if (clause && clause.length <= room) {
        kept += (kept ? '；' : '') + clause;
        keptCount++;
      }
    }
    return { excerpt: kept.length === limit ? kept : kept + '…', omitted: readings.length - keptCount };
  }
  function reconciliationExcerpt(text, limit) {
    return reconciliationMetricExtract(text, limit).excerpt;
  }
  async function reconcileArchFromModules(a) {
    if (!a) return tell('请先建立项目架构后再执行模块反哺校准。');
    if (a.projected) {
      a = await fullCockpitArchitecture(a);
      if (!a) return;
    }
    if (a.localOnly || a.detail?.localOnly) return tell('本版架构包含限本机的依据，请改用允许外发的版次。');
    const cards = reconciliationCards(), owners = moduleOwners(a), doneModules = completedArchModules(a, cards, owners);
    if (!doneModules.length) return tell('当前尚无已交付或已验证的片内模块，请先完成个体模块设计后再反哺校准顶层架构。');
    const source = '项目架构 V' + a.rev;
    const done = new Set(doneModules.map((m) => m.block.id));
    const singleLine = (value) => (value || '').replace(/\s+/g, ' ').trim();
    const pending = cleanArchTopology(a.topology).blocks.filter((b) => !done.has(b.id))
      .map((b) => short(singleLine(b.name), 48, 48));
    const runs = doneModules.map((m) => m.matchedRun).filter(Boolean);
    const references = new Set(runs.flatMap((r) => runBasisIds(r, null)));
    const include = reusableBasis(cards.filter((c) => {
      const owner = owners.material(c);
      return owner ? done.has(owner.id) : references.has(c.id);
    }).map((c) => c.id));
    const makeIntro = (omittedNotice = '') => [
      `依据${source}${a.title ? '《' + short(singleLine(a.title), 80, 80) + '》' : ''}执行 Bottom-Up 模块实算反哺校准。按同一工况对账，未验证的推算与沙盒记录须单列，缺失读数保留待核。`,
      '待完成或需复查模块（保留原配额）：' + (pending.join('、') || '无'),
      '已有交付与验证材料' + omittedNotice + '：',
    ].join('\n');
    // Reserve every module's line (including its newline) before spending any space on port descriptions.
    const buildEvidence = (introLength) => {
      const lineLimit = Math.floor((3999 - introLength) / doneModules.length) - 1;
      let omittedTotal = 0;
      const rows = doneModules.map((m) => {
        const target = m.block.targets || '', actual = singleLine(m.matchedRun?.conclusionBrief);
        let compactTags = false;
        let labelCost = (target ? '｜原配额：'.length : 0) + (actual ? '｜实算摘要：'.length : 0);
        const runId = m.matchedRun?.id || m.sourceRunId || '';
        const fromRun = m.materialId && runId ? ' · 作业 ' + runId : '';
        let nameLimit = Math.max(4, Math.floor(lineLimit / 6));
        let head = `• ${short(singleLine(m.block.name), nameLimit, nameLimit)} [${m.evidence}${fromRun}]`;
        const needsCompact = () => labelCost ? lineLimit - head.length - labelCost < 36 : head.length > lineLimit;
        if (needsCompact()) {
          nameLimit = Math.max(4, Math.min(10, Math.floor(lineLimit / 12)));
          const compactEvidence = m.evidence.replace(/\s*·\s*r\d+(?:（[^）]*）)?$/, '');
          head = `• ${short(singleLine(m.block.name), nameLimit, nameLimit)} [${compactEvidence}${fromRun}]`;
          if (needsCompact()) {
            compactTags = true;
            labelCost = (target ? '｜配:'.length : 0) + (actual ? '｜实:'.length : 0);
            nameLimit = Math.max(3, Math.min(4, Math.floor(lineLimit / 28)));
            const ultraEvidence = m.materialId ? `${m.isSandbox ? '沙' : '图'}${m.materialId}` : compactEvidence;
            const ultraRun = m.materialId && runId ? '·作' + runId : fromRun;
            head = `• ${short(singleLine(m.block.name), nameLimit, nameLimit)}[${ultraEvidence}${ultraRun}]`;
          }
        }
        const room = Math.max(0, lineLimit - head.length - labelCost);
        const reserveActual = hasQuantitativeReading(actual) ? 1 : 0;
        const firstBudget = Math.max(0, Math.min(room - reserveActual, Math.max(Math.floor(room / 2), room - actual.length)));
        const first = reconciliationExcerpt(target, firstBudget);
        const actualPick = reconciliationMetricExtract(actual, room - first.length);
        let summary = actualPick.excerpt;
        if (!summary && reserveActual && room > first.length) summary = '…';
        const targetPick = reconciliationMetricExtract(target, room - summary.length);
        let targets = targetPick.excerpt;
        if (!targets && hasQuantitativeReading(target) && room > summary.length) targets = '…';
        omittedTotal += targetPick.omitted + actualPick.omitted;
        const targetTag = compactTags ? (targetPick.omitted ? '｜配!' : '｜配:') : (targetPick.omitted ? '｜原配额！' : '｜原配额：');
        const actualTag = compactTags ? (actualPick.omitted ? '｜实!' : '｜实:') : (actualPick.omitted ? '｜实算摘要！' : '｜实算摘要：');
        const line = head + (targets ? targetTag + targets : '') + (summary ? actualTag + summary : '');
        const remaining = lineLimit - line.length - '｜原接口：'.length;
        return m.block.interface && remaining > 7 ? line + '｜原接口：' + reconciliationExcerpt(m.block.interface, remaining) : line;
      });
      return { rows, omittedTotal };
    };
    let intro = makeIntro();
    let { rows: evidence, omittedTotal } = buildEvidence(intro.length);
    if (omittedTotal > 0) {
      const reservedIntro = makeIntro('（省略定量读数 9999 项）');
      ({ rows: evidence, omittedTotal } = buildEvidence(reservedIntro.length));
      intro = makeIntro(`（省略定量读数 ${Math.min(9999, omittedTotal)} 项）`);
    }
    return startFlow({ ...defaultTask('design'), deliveryTarget: 'architecture', sourceArchRev: Number(a.rev),
      ...pmicContextualSubtasks('system', intro), include, task: [intro, ...evidence].join('\n'),
      accept: `以${source}为基线交付新版架构，逐项列出原配额、实算值、证据来源、差值和裕量。重调平四本系统总账，更新 Verilog-A 模型与 aw-topology 模块任务书，列明剩余挂账和复验条件。` });
  }
  function architectureReviewTask(history, primary) {
    const intro = '综合历版架构全量重评。对照现行规格与模块经验卡，逐版核实模块划分、配额和接口，剔除过期假设，逐项核销风险或列出复验条件。';
    const line = (value) => String(value ?? '').replace(/\s+/g, ' ').trim();
    // short appends an ellipsis outside its limit. Reserve that unit, plus every revision and risk line.
    const clip = (text, limit) => text.length <= limit ? text : short(text, limit - 1, limit - 1);
    const riskLimit = Math.min(320, Math.floor(960 / history.length));
    const rows = history.map(({ arch, blocks, placeholder }) => {
      const title = clip(line(arch.title) || '未命名', 80);
      const status = ({ needs_verify: '待验证架构', needs_decision: '待拍板架构' })[arch.status]
        || archStatuses[arch.status] || '待复核架构';
      const scope = placeholder ? '占位拓扑，核对是否仅为局部子模块小结'
        : !blocks.length ? '缺少片内模块划分，需查原稿'
        : blocks.length === 1 ? '单模块，按局部子模块小结核对' : `${blocks.length} 个片内模块`;
      const head = `项目架构 V${arch.rev}《${title}》${arch === primary ? '（重评基线）' : ''} · ${status} · 目标 R${arch.goalRev || '?'} · ${scope}`;
      const risks = (arch.openRisks || []).map(line).filter(Boolean);
      const riskRoom = Math.max(12, Math.floor(riskLimit / (risks.length || 1)) - 1);
      const tail = risks.length ? '\n待核销风险　' + clip(risks.map((r) => clip(r, riskRoom)).join('；'), riskLimit) : '';
      return { head, blocks, tail };
    });
    // Share the remaining space in proportion to the number of real modules in each version.
    const room = rows.reduce((n, r) => n - r.head.length - r.tail.length - 1, 3999 - intro.length);
    const count = rows.reduce((n, r) => n + r.blocks.length, 0);
    const perBlock = Math.floor(room / Math.max(1, count));
    const describe = (block) => {
      if (perBlock < 4) return '';
      const fields = [['配额', block.targets], ['接口', block.interface]].filter(([, value]) => value);
      let result = ' · ' + clip(line(block.name), Math.min(64, perBlock - 3));
      fields.forEach(([label, value], i) => {
        const budget = Math.floor((perBlock - result.length) / (fields.length - i)) - 3;
        if (budget > 1) result += ' ' + label + reconciliationExcerpt(value, budget);
      });
      return result;
    };
    return [intro, ...rows.map(({ head, blocks, tail }) => head + blocks.map(describe).join('') + tail)].join('\n');
  }
  async function reevaluateAllArchitectures(expectedRev) {
    const root = $('archPage'), a = root?.architecture;
    if (!a || root?.getAttribute('aria-busy') === 'true' || (expectedRev && String(a.rev) !== String(expectedRev)))
      return tell('架构已更新，请重新选择。');
    const current = guardUI(true), pid = project();
    const viewing = () => current() && project() === pid && $('archPage') === root &&
      root.architecture === a && root.getAttribute('aria-busy') !== 'true';
    const data = await get('architecture');
    if (!viewing()) return;
    if (data.projectId !== pid) throw Error(projectHint);
    const versions = (data.versions || []).filter((v) => !v.localOnly)
      .sort((x, y) => y.rev - x.rev).slice(0, 8).reverse();
    const history = [];
    for (const v of versions) {
      const det = await get('architecture', { rev: v.rev });
      if (!viewing()) return;
      const arch = det.architecture;
      if (det.projectId !== pid || !arch || arch.rev !== v.rev) throw Error(projectHint);
      if (arch.localOnly) continue;
      const all = cleanArchTopology(arch.topology).blocks;
      const blocks = all.filter((b) => !/(?:参考模块.*|职责与接口)待核/s.test(b.summary));
      history.push({ arch, blocks, placeholder: all.length > 0 && !blocks.length });
    }
    if (!history.length) return tell('历版架构均含限本机依据，请先核对允许外发的版次。');
    const systems = history.filter((row) => row.blocks.length > 1);
    const candidates = systems.length ? systems : history.filter((row) => row.blocks.length === 1);
    const primary = (candidates.findLast(({ arch }) => arch.status === 'verified') || candidates.at(-1) || history.at(-1)).arch;
    const task = architectureReviewTask(history, primary);
    // Mirror the packet's required forward pins and reverse counterexamples.
    const active = new Map(state.cards.filter((c) => c.projectId === pid && cardLibrary(c) === 'project' &&
      c.state === 'active' && !c.stale && !c.staleReasons?.length && !isLocalOnlyCard(c)).map((c) => [c.id, c]));
    const counterexamples = new Map();
    for (const c of active.values()) {
      if (c.kind !== 'counterexample') continue;
      for (const ref of c.effectiveRefs || c.refs || []) {
        if (active.get(ref.id)?.rev !== ref.rev) continue;
        if (!counterexamples.has(ref.id)) counterexamples.set(ref.id, []);
        counterexamples.get(ref.id).push(c.id);
      }
    }
    const reserve = (id, ids) => {
      const pending = [id];
      while (pending.length) {
        const key = pending.pop(), c = active.get(key);
        if (!c || ids.has(key)) continue;
        ids.add(key);
        for (const ref of c.effectiveRefs || c.refs || []) pending.push(ref.id);
        pending.push(...(counterexamples.get(key) || []));
      }
    };
    let reserved = new Set();
    for (const c of active.values()) {
      if (c.kind === 'target' || fixedBasis(c) || c.tags?.includes('器件选型表')) reserve(c.id, reserved);
    }
    const include = [];
    for (const id of reusableBasis(reconciliationCards().map((c) => c.id))) {
      if (include.length >= 32 || reserved.size >= 60) break;
      if (reserved.has(id)) continue;
      const next = new Set(reserved);
      reserve(id, next);
      if (next.size > 60) continue;
      reserved = next;
      include.push(id);
    }
    return startFlow({ ...defaultTask('design'), deliveryTarget: 'architecture', sourceArchRev: Number(primary.rev),
      ...pmicContextualSubtasks('system', task), activeTierPreset: 'system_4mod', include, task: short(task, 3999, 3999),
      accept: '对照历版项目架构与现行规格、模块经验卡去伪存真，剔除误混入的局部草稿或过期假设，吸收各版有效模块划分、接口语义与实算修正。按四本系统总账净值重评并交付统一的新版项目架构、Spectre Verilog-A 行为级模型与 P1～P3 模块任务书。' });
  }
  async function startArchTask(action, a, block, section) {
    if (action === 'designArchModule' && a.projected) {
      // State projections can omit charter fields and truncate signals. Join any in-flight diagram read.
      a = await fullCockpitArchitecture(a);
      if (!a) return;
      block = a.topology.blocks.find((item) => item.id === block?.id);
    }
    const source = '项目架构 V' + a.rev;
    const origin = pmic && a.rev ? { sourceArchRev: Number(a.rev) } : {};
    if (action === 'refreshArchFromSpecs') {
      const include = (a.updatedSpecs || []).filter((s) => s.id && !s.stale && (!s.state || s.state === 'active'))
        .map((s) => s.id);
      return startFlow({ ...defaultTask('design'), ...origin, deliveryTarget: 'architecture', include,
        workers: ['architect', 'rd_budget', 'rd_interface'],
        task: short(`局部刷新${source}《${a.title}》。按新版依据逐条核对受影响的章节、模块职责、信号接口与预算，保留其余设计。\n变更：${archChanges(a).join('、')}`, 3999, 3999),
        accept: '列明变更依据和受影响的章节，保留未受影响的设计，单列缺失依据与待验证项。' });
    }
    const bySection = action === 'designArchSection';
    if (bySection ? !section : !block) return tell('请重新选择要设计的模块或章节。');
    const name = bySection ? archSectionName(section.split('\n')[0].replace(/^\s*##\s+|\s+#+\s*$/g, '')) : block.name;
    const module = bySection ? archSectionMatcher(a.topology)(name).match : block;
    if (origin.sourceArchRev && module?.id) origin.sourceBlockId = module.id;
    const boundary = [
      module?.phase && `攻关批次：${archPhaseLabels[module.phase] || module.phase}`,
      module?.targets && `顶层分配配额与指标：${module.targets}`,
      module?.interface && `接口电平阻抗与扇出边界：${module.interface}`,
      module?.summary, module?.signals?.join(' · '),
      ...(module ? archConnections(a.topology, module) : []), bySection && section].filter(Boolean).join('\n');
    return startFlow({ ...defaultTask('design'), ...origin, deliveryTarget: 'cards', workers: ['design', 'rd_budget'],
      ...(pmic ? { ...pmicContextualSubtasks('module', { moduleName: name }), activeTierPreset: 'module_3sub' } : {}),
      task: short(`依据${source}，开展「${name}」子模块设计。核算参数与接口预算，明确工况、约束和待验证项。\n职责与信号边界：\n${boundary}`, 3999, 3999),
      accept: tierPresetAcceptance.module_3sub });
  }
  function pmicModuleName(contextText) {
    if (contextText?.moduleName) return contextText.moduleName.trim();
    const text = String(contextText || '').replace(/^接续上一轮「.*」的下一步建议：\n/, '');
    const name = (text.match(/开展\s*「([^」\n]+)」\s*(?:子模块设计|M[1-4]\b[^，。\n]*深化迭代)/) || text.match(/「([^」\n]+)」/) ||
      text.match(/(?:模块名称|模块名|模块|moduleName)\s*[:：=]\s*([^\n，。；,;]+)/i) ||
      text.match(/根据材料 (.+?) V\d+ · r\d+/))?.[1].trim() || '';
    return name.replace(/\s*[·\-—]\s*子模块设计$/, '');
  }
  function pmicContextualSubtasks(tier, contextText = '', domain = 'circuit') {
    const preset = (key) => tierPresets.find(([id]) => id === key)[4];
    const archEval = domain === 'arch_eval';
    if (archEval) tier = 'subblock_opt';
    const context = typeof contextText === 'string' ? contextText : contextText?.moduleName || '';
    const primaryText = tier === 'module' ? context.split(/\n\s*(?:职责与信号边界\s*[:：]|【关联项目目标)/, 1)[0] : context;
    const modName = pmicModuleName(typeof contextText === 'string' ? primaryText : contextText);
    const label = modName && !archEval && tier !== 'system' ? `「${short(modName, 42, 42)}」` : '';
    const layout = domain === 'layout' || hasLayoutIntent(primaryText);
    let rows;
    if (archEval) rows = preset('arch_route_eval');
    else if (tier === 'system') {
      rows = preset('system_4mod');
      // A historical title can mention a previous bottom-up reconciliation.
      if (!(pmic && context.trimStart().startsWith('综合历版架构全量重评。'))) {
        if ([...context.matchAll(PMIC_RECONCILIATION_RE)].some((match) => !match[1])) rows = reconciliationRows;
        else if (PMIC_MULTI_RAIL_RE.test(context)) rows = [...rows, multiRailRow];
      }
    } else if (tier !== 'module') rows = preset(layout ? 'opt_3layout' : 'opt_3circuit');
    else if (layout) rows = [
      ['layout', '匹配共质心与 Dummy 保护环规划', '核对匹配单元的共质心、朝向、Dummy 与保护环边界，量化梯度误差及面积代价。'],
      ['layout', '敏感网络屏蔽与单点地布线', '对照节点阻抗和回流路径，评估屏蔽、单点地与走线对称的寄生及噪声代价。'],
      ['rd_floorplan', '功率热源等温线与衬底隔离核查', '对照器件分组与回流规划，核查功率热源等温线、衬底耦合及保护环连续性，给出隔离间距依据。', 2],
      ['rd_interconnect', '大电流金属堆叠过孔阵列与 IR-Drop 寄生核查', '按布局和回流路径核算金属堆叠、过孔阵列的电迁移裕量、压降及寄生，列出 DRC、LVS 与 PEX 回验点。', 2],
    ];
    // Prefer a named module over incidental signal names in its imported interface.
    else rows = pmicCircuitRows(modName) || pmicCircuitRows(primaryText) || preset('module_3sub');
    const subtasks = rows.map(([worker, title, goal, wave]) => ({
      worker, title: tier === 'module' ? label + title : title.replace('：', '：' + label),
      goal: label + goal, ...(wave === 2 ? { wave } : {}),
    }));
    return { taskTier: tier, researcher: 'feasibility', subtasks };
  }
  function pmicCircuitRows(context) {
    if (/基准|带隙|偏置|电流源|(?<![A-Za-z0-9_])(?:BGR|VREF|PTAT|Bandgap|Bias)(?![A-Za-z0-9_])/i.test(context)) return [
      ['design', '核心基准核与温漂补偿支路', '比较温漂补偿策略，推导温度系数抵消条件，量化曲率、失配和修调后的精度裕量。'],
      ['design', '启动与电源抑制（PSRR）支路', '校核慢上电和低温启动，量化启动时间、退出漏电与各频段 PSRR。'],
      ['design', '多路偏置镜像与输出缓冲支路', '按基准精度和启动裕量分配偏置电流，核算镜像失配、输出顺从范围、负载响应及 Iq 合计。', 2],
      ['rd_floorplan', '匹配对称规划与热梯度隔离核查', '按基准核与启动支路的敏感度核算匹配误差、热漂移和衬底干扰，比较隔离与面积的折中。', 2],
    ];
    if (/驱动|功率|开关管|死区|自举|电荷泵|(?<![A-Za-z0-9_])(?:Charge\s*Pump|HS|LS|SW|Boot|Power|Driver|FET|LDMOS)(?![A-Za-z0-9_])/i.test(context)) return [
      ['design', '主功率管分段与死区控制支路', '按耐压、导通电阻和栅电荷比较分段与死区策略，核算直通、续流损耗与热裕量。'],
      ['design', '电平移位与自举供电支路', '核算跨域电平、传播偏差、自举电荷收支与极限占空比下的供电裕量。'],
      ['design', '峰值拉灌驱动与dV/dt抗扰支路', '按实算栅电荷、死区与自举裕量推导拉灌电流和边沿时间，比较开关损耗、误导通与振铃风险。', 2],
      ['rd_interconnect', '大电流功率回路寄生与SW/PGND压降核查', '依据功率管分段和供电窗口，核算 SW/PGND 回路寄生、尖峰压降及金属与过孔电流密度。', 2],
    ];
    if (/调制|斜坡|锯齿波|振荡器|电流采样|零电流|(?<![A-Za-z0-9_])(?:PWM|PFM|COT|OSC|CSA|Sense|ZCD)(?![A-Za-z0-9_])/i.test(context)) return [
      ['design', '斜坡与电流采样核心支路', '推导斜率、采样增益与噪声边界，核算采样带宽及次谐波风险。'],
      ['design', '调制比较与脉冲逻辑支路', '比较调制与脉冲生成策略，核算比较器过驱、传播延迟和可分辨最小脉宽。'],
      ['design', '模式切换与占空比边界支路', '结合斜坡、实算延迟与脉宽，量化轻重载切换纹波、占空比极限和瞬态恢复。', 2],
      ['rd_budget', '传播延迟、失调抖动与翻转阈值预算核查', '按采样斜率和比较延迟折算输入失调、噪声与时钟抖动，核对翻转阈值裕量并给出配额调整建议。', 2],
    ];
    if (/寄存器|状态机|译码|序列仲裁|数字逻辑|串行协议|数字接口|跨时钟域|(?<![A-Za-z0-9_])(?:I2C|SPI|PMBus|FSM|DVS|VID)(?![A-Za-z0-9_])/i.test(context)) return [
      ['design', '状态机与控制主路径支路', '列出状态、转移和仲裁条件，核算控制延迟与异常恢复时间。'],
      ['design', '寄存器映射与译码支路', '核对字段权限、复位值、原子更新和译码冲突，明确写入生效边界。'],
      ['design', '跨时钟域同步与复位毛刺防护支路', '根据控制路径与译码时序推导同步和复位释放窗口，核算毛刺、丢脉冲与亚稳风险。', 2],
      ['rd_interface', '数模控制接口电平、同步时序与异常默认值核查', '按状态转移和寄存器定义核对数模电平、更新握手与异常默认态，量化时序余量。', 2],
    ];
    if (/比较器|保护|过流|过温|过压|欠压|迟滞|软启动|时序|(?<![A-Za-z0-9_])(?:UVLO|OVP|OCP|OTP|POR|PG|Sequencing|Hiccup)(?![A-Za-z0-9_])/i.test(context)) return [
      ['design', '迟滞比较与阈值基准输入级', '核算采样比、输入失调和迟滞窗口，给出最坏触发与释放点。'],
      ['design', '消隐滤波与抗毛刺延时支路', '按噪声与瞬态边界核算消隐时间、滤波延迟和漏检风险。'],
      ['design', '故障仲裁锁存与恢复输出级', '结合阈值和消隐实参，比较故障优先级、锁存与重试策略，量化关断与带载恢复时序。', 2],
      ['rd_interface', '跨压域故障握手、毛刺抗扰与时序边界核查', '按触发与延时窗口核对跨域握手、掉电默认态、误触发及故障漏报，评估关断时间与 SOA 的差额。', 2],
    ];
    if (/误差放大|运放|环路|补偿|(?<![A-Za-z0-9_])(?:EA|OTA|LDO)(?![A-Za-z0-9_])/i.test(context)) return [
      ['design', '输入采样与高增益核心级', '依据输入共模与源阻抗比较增益、失调、噪声及跨导效率，给出各工况工作点。'],
      ['design', '摆幅钳位与静态偏置级', '核算摆幅、压差、静态电流与限幅恢复，比较偏置配额和动态裕量。'],
      ['design', '零极点补偿与输出驱动级', '按实算增益、摆幅和偏置比较补偿与驱动策略，核对负载边界下的相位裕度与瞬态恢复。', 2],
      analogLayoutCheck,
    ];
    return null;
  }
  function isArchRouteEval(d) {
    if (d.taskTier !== 'subblock_opt') return false;
    const rows = d.subtasks || (d.steps || []).filter((s) => s.phase === 'work' && s.coreSubtask &&
      !['research', 'feasibility'].includes(s.worker));
    return rows.length > 0 && rows.every((s) => s.worker === 'architect');
  }
  const archInspectorHint = '<small class="muted">点击模块查看信号、任务书与对应章节。元件参数及连接需对照原理图与仿真结果复核。</small>';
  function archReconcileButton(a) {
    const count = completedArchModules(a).length;
    return count ? btn('reconcileArchFromModules', `🔄 汇总已完成模块反哺校准（${count}/${cleanArchTopology(a.topology).blocks.length}）`,
      String(a.rev), 'secondary') : '';
  }
  function refreshArchProgress(root) {
    const a = root.architecture;
    const slot = root.querySelector('.arch-heading [data-arch-reconcile]');
    if (slot) updatePolledHtml(slot, archReconcileButton(a));
    const key = root.querySelector('.arch-svg-block.is-active')?.dataset.key;
    if (!key) return;
    const active = cleanArchTopology(a.topology).blocks.find((b) => b.id === key);
    if (active) selectArchBlock(active, false);
  }
  function archVerilogA(markdown) {
    const fence = /^[ \t]*(`{3,}|~{3,})[ \t]*verilog-?a\b[^\n]*\n([\s\S]*?)^[ \t]*\1[ \t]*\r?$/gim;
    return [...markdown.matchAll(fence)].map((match) => match[2].trimEnd()).filter(Boolean);
  }
  const moduleArchCache = new Map();
  const moduleNameKey = (name) => moduleStem(String(name || '').normalize('NFKC').toLowerCase().trim().replace(/\s+/g, ' '));
  function findModuleArchSummaryForBlock(block) {
    const rows = state.moduleArchitectures || [], stem = moduleNameKey(block.name);
    return (block.id && rows.find((m) => m.moduleId === block.id || m.moduleKey === block.id)) ||
      (stem && rows.find((m) => moduleNameKey(m.moduleName) === stem));
  }
  function findModuleArchSummaryForRun(r) {
    return (state.moduleArchitectures || []).find((m) => m.runId === r.id) ||
      findModuleArchSummaryForBlock({ id: r.coreBlockId || r.sourceBlockId, name: pmicModuleName(r.task) });
  }
  async function loadModuleArchitecture(moduleKey, rev = '') {
    const pid = project(), epoch = projectEpoch;
    const latestRev = state.moduleArchitectures?.find((m) => m.moduleKey === moduleKey)?.rev;
    const key = pid + ':' + moduleKey + ':' + (rev || latestRev);
    let request = moduleArchCache.get(key);
    if (!request) {
      request = get('moduleArchitecture', { module: moduleKey, ...(rev ? { rev } : {}) });
      moduleArchCache.set(key, request);
    }
    try {
      const data = await request, detail = data.moduleArchitecture;
      if (stopped || epoch !== projectEpoch || data.projectId !== pid || data.moduleKey !== moduleKey ||
          moduleArchCache.get(key) !== request) throw Error(projectHint);
      if (!detail || String(detail.rev) !== String(rev || latestRev || data.currentRev))
        throw Error('模块架构版次已变化，请刷新后重新选择。');
      return data;
    } catch (e) {
      if (moduleArchCache.get(key) === request) moduleArchCache.delete(key);
      throw e;
    }
  }
  async function refreshModuleArchitecture(res, blockId, blockName) {
    const pid = project(), epoch = projectEpoch;
    const prefix = pid + ':' + (res.moduleKey || res.moduleArchitecture?.moduleKey || blockId) + ':';
    for (const key of moduleArchCache.keys()) if (key.startsWith(prefix)) moduleArchCache.delete(key);
    if (blockId && $('archPage')) $('archPage').pendingBlock = blockId;
    await refresh(pid, true);
    if (!stopped && epoch === projectEpoch)
      toast(`已生成「${res.moduleArchitecture?.moduleName || blockName || '本模块'}」模块架构 V${res.rev || res.moduleRev}`);
  }
  const standaloneArchStyle = `<style>
    .arch-die { fill: #f8fafc; stroke: #94a3b8; stroke-width: 1.5; }
    .arch-pad { fill: #ffffff; stroke: #475569; stroke-width: 1.4; }
    .arch-wire, .arch-svg-flow path, .arch-feedback { fill: none; stroke: #475569; stroke-width: 1.5; }
    .arch-wire-inferred { stroke-dasharray: 5 4; }
    .arch-terminal, .arch-junction, #arch-arrow path { fill: #334155; stroke: #334155; }
    #arch-grid circle { fill: #cbd5e1; }
    .arch-svg-block rect { fill: #ffffff; stroke: #64748b; stroke-width: 1.6; }
    .arch-svg-block[data-group="power"] rect { stroke: #d97706; fill: #fffbeb; }
    .arch-svg-block[data-group="control"] rect { stroke: #2563eb; fill: #eff6ff; }
    .arch-svg-block[data-group="analog"] rect { stroke: #059669; fill: #ecfdf5; }
    .arch-svg-block[data-group="protect"] rect { stroke: #dc2626; fill: #fef2f2; }
    .arch-legend[data-group="power"] circle { fill: #d97706; }
    .arch-legend[data-group="control"] circle { fill: #2563eb; }
    .arch-legend[data-group="analog"] circle { fill: #059669; }
    .arch-legend[data-group="protect"] circle { fill: #dc2626; }
    .arch-block-name { font: 600 12.5px system-ui, "Microsoft YaHei", sans-serif; fill: #0f172a; text-anchor: middle; }
    .arch-block-signals, .arch-flow-label, text { font: 11.5px system-ui, "Microsoft YaHei", sans-serif; fill: #334155; text-anchor: middle; }
    .arch-label-bg { fill: #ffffff; stroke: #cbd5e1; stroke-width: 1; }
    .arch-zone { font: 600 12px system-ui, "Microsoft YaHei", sans-serif; fill: #475569; text-anchor: middle; }
  </style>`;
  function exportModuleArchMd(detail, safeName) {
    downloadBlob(new Blob([detail.cleanMarkdown || detail.markdown], { type: 'text/markdown;charset=utf-8' }),
      `${safeName}_模块架构_V${detail.rev}.md`);
  }
  function exportModuleArchSvg(detail, safeName) {
    const clean = cleanArchTopology(detail.topology);
    if (!clean.blocks.length && !clean.pins.length) return tell('此版模块架构缺少支路与端口，请先补充信号流。');
    const svg = drawArchSvg(clean, false, false).match(/<svg\b[\s\S]*?<\/svg>/)[0]
      .replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ')
      .replace('<defs>', '<defs>' + standaloneArchStyle);
    downloadBlob(new Blob([svg], { type: 'image/svg+xml;charset=utf-8' }), `${safeName}_支路框图_V${detail.rev}.svg`);
  }
  function exportModuleArchVa(detail, safeName) {
    const models = archVerilogA(detail.markdown || '');
    if (!models.length) return tell('此版模块架构中未找到 Verilog-A 代码块。');
    downloadBlob(new Blob([models.join('\n\n') + '\n'], { type: 'text/plain;charset=utf-8' }), `${safeName}_v${detail.rev}.va`);
  }
  async function openPatchSystemArch(moduleKey, rev) {
    if ($('panel').open && !discardPanel()) return;
    const current = guardUI(true), root = $('archPage');
    const baseRev = root?.architecture?.rev || state.architectures?.[0]?.rev;
    if (!baseRev) return tell('请先建立包含目标模块的系统架构。');
    const [{ moduleArchitecture: mod }, { architecture: base }] = await Promise.all([
      loadModuleArchitecture(moduleKey, rev), get('architecture', { rev: baseRev }),
    ]);
    if (!current() || (root && root.architecture?.rev !== baseRev)) return;
    if (base?.rev !== baseRev) return tell('系统架构版次已变化，请刷新后重试。');
    const blocks = cleanArchTopology(base.topology).blocks, name = moduleNameKey(mod.moduleName);
    const target = blocks.find((b) => b.id === mod.moduleId) || blocks.find((b) => name && moduleNameKey(b.name) === name);
    if (!target) return tell(`项目架构 V${baseRev} 中未找到「${mod.moduleName}」，请核对模块编号与名称。`);
    const charter = mod.charter || {}, signals = charter.signals?.length ? charter.signals : target.signals;
    const form = modal(`部分替代至系统架构 · ${mod.moduleName}`, `
      ${note(`仅局部更新系统架构中的「${mod.moduleName}」单个模块配额、接口与章节，其余片内模块、封装引脚及无关信号连线保持 V${baseRev} 原样不变（0 次模型调用）。`)}
      <div class="hgroup">${tag('模块架构 V' + mod.rev, 'info')}${tag('目标模块 · ' + target.name)}</div>
      ${field('模块职责与摘要', 'summary', charter.summary || target.summary, 240, '', 2)}
      ${field('定量配额与目标', 'targets', charter.targets || target.targets, 240, '', 2)}
      ${field('上下游接口与扇出边界', 'interface', charter.interface || target.interface, 240, '', 2)}
      ${field('接口信号（逗号分隔）', 'signals', signals.join(', '), 4000)}
      ${field('修订原因', 'reason', '', 1000, '记录配额变化、工况及对上下游的影响', 2)}`,
    '确认局部替代并生成新版', async (fd, f) => {
      const live = guardUI(), pid = project();
      const signalsList = [...new Set(fd.get('signals').split(/[,，、;；\s]+/).filter(Boolean))];
      const res = await mutation({ action: 'patchSystemArchWithModule', moduleKey: mod.moduleKey, moduleRev: mod.rev,
        baseArchRev: baseRev, summary: fd.get('summary').trim(), targets: fd.get('targets').trim(),
        interface: fd.get('interface').trim(), signals: signalsList, reason: fd.get('reason').trim() }, (f.dataset.rid ||= uid()));
      if (!live()) return;
      selectedArchRev = String(res.rev);
      await refresh(pid, true, true);
      if (!live()) return;
      close();
      if ($('archPage')) $('archPage').pendingBlock = target.id;
      nav('arch', { archRev: selectedArchRev });
      if ($('archPage')) $('archPage').pendingBlock = target.id;
      toast(`已局部替代「${mod.moduleName}」并生成项目架构 V${res.rev}`);
    });
    form.addEventListener('input', () => { delete form.dataset.rid; });
  }
  function moduleArchButtons(mod) {
    const button = (action, label) => btn(action, label, mod.moduleKey, 'mini secondary', `data-rev="${h(mod.rev)}"`);
    return button('exportModuleArchMd', '⬇ 导出模块架构 (.md)') +
      button('exportModuleArchSvg', '⬇ 导出支路框图 (.svg)') +
      (mod.hasVerilogA || archVerilogA(mod.markdown || '').length ? button('exportModuleArchVa', '⬇ 导出模块模型 (.va)') : '') +
      (projectReadOnly() ? '' : button('openPatchSystemArch', '🔀 部分替代至系统架构'));
  }
  function moduleArchRunBar(r) {
    const mod = findModuleArchSummaryForRun(r);
    if (!mod && (!r.done || projectReadOnly())) return '';
    return `<section class="mod-arch-run-bar panel" data-run-module-arch>
      ${mod ? `<b>${h(mod.moduleName)} · 模块架构 V${h(mod.rev)}</b>` : ''}
      <div class="buttonbar">${mod ? moduleArchButtons(mod) : ''}
        ${r.done > 0 && mod?.runId !== r.id ? btn('extractModuleArchFromRun',
          mod ? '🔄 用本轮成果更新模块架构' : '🧩 提取生成本模块架构（直出 .md / .svg / .va）', r.id, 'mini primary') : ''}
      </div></section>`;
  }
  function showModuleArchPanel(panel, block, progress, previous) {
    const mod = findModuleArchSummaryForBlock(block), run = progress.matchedRun;
    const attrs = `data-block-id="${h(block.id)}" data-block-name="${h(block.name)}"`;
    const extract = run?.done > 0 && (!mod || !['queued', 'running', 'waiting', 'asking'].includes(run.state))
      ? btn('extractModuleArchFromRun', mod ? '🔄 从模块作业刷新' : '🧩 从已完成作业提取模块架构', run.id, 'mini secondary', attrs) : '';
    const head = `<div class="hgroup"><h4>本模块架构与内部支路</h4>${tag('独立归档 · 不占系统架构版次', 'info')}</div>`;
    if (!mod) {
      panel.innerHTML = head + `<small class="muted">本模块尚无独立架构。</small>
        <div class="buttonbar">${extract}${btn('openModuleSignalFlow', '⚡ 快速生成本模块支路图', block.id, 'mini secondary', attrs)}</div>`;
      return;
    }
    // Polling other jobs must preserve the chosen module version, preview and diagram zoom.
    panel.signature = JSON.stringify([mod.moduleKey, mod.rev, block.id, block.name, extract, projectReadOnly()]);
    if (previous?.signature === panel.signature && previous.querySelector('[data-do=exportModuleArchMd]')) {
      panel.replaceWith(previous);
      return;
    }
    async function display(rev) {
      panel.innerHTML = head + note('正在读取模块架构…');
      try {
        const { moduleArchitecture: detail, versions = [] } = await loadModuleArchitecture(mod.moduleKey, rev);
        if (!panel.isConnected) return;
        const options = versions.map((v) => option(v.rev, 'V' + v.rev, detail.rev)).join('');
        const selected = { ...detail, hasVerilogA: detail.rev === mod.rev && mod.hasVerilogA };
        // Keep marker and pattern references local to the second diagram.
        const diagram = renderArchSvg(detail.topology, false)
          .replace(/(id="|url\(#)arch-(grid|arrow)\b/g, '$1mod-arch-$2');
        panel.innerHTML = head + `<div class="row"><div class="hgroup"><b>模块架构 V${h(detail.rev)}</b>
          ${versions.length > 1 ? `<select data-mod-arch-rev aria-label="切换模块架构版本">${options}</select>` : ''}
          ${detail.sysArchRev ? tag('依据项目架构 V' + detail.sysArchRev) : ''}</div>
          <div class="buttonbar">${moduleArchButtons(selected)}${extract}</div></div>
          <div class="mod-arch-diagram">${diagram}</div>
          <details><summary>查看模块架构详情与支路结论</summary>
            <article class="arch-document">${renderArchMarkdown(detail.cleanMarkdown || detail.markdown, false, { step: true })}</article>
          </details>`;
        const select = panel.querySelector('[data-mod-arch-rev]');
        if (select) select.onchange = () => display(select.value);
      } catch (e) {
        if (panel.isConnected) panel.innerHTML = head + note(e.message, true) + extract;
      }
    }
    display(mod.rev);
  }
  function archReport(a, versions, report, latestRev, local, diagram) {
    const title = archStatuses[a.status] || '待复核架构', risks = a.openRisks || [];
    const hasTopology = a.topology?.blocks?.length || a.topology?.pins?.length || a.topology?.application;
    const archViewingRev = Number(a.rev);
    const options = versions.map((v, i) =>
      option(v.rev, 'V' + v.rev + ' · ' + (i ? short(v.reason || v.title || smallDate(v.at), 24) : '最新'), a.rev));
    return `<header class="arch-heading stack compact">
      <div class="row">
        <div class="hgroup"><h1>项目架构</h1>
          <select id="archRevSel" aria-label="切换架构版本">${options.join('')}</select>
          ${pmic && archViewingRev && latestRev && archViewingRev !== Number(latestRev)
            ? `<span class="arch-history-notice" role="status">正在查看 V${archViewingRev} · 历史版
                ${btn('latestArch', '返回最新', '', 'mini')}</span>` : ''}
          ${pmic && a.status === 'verified'
            ? tag(a.engineeringVerified ? '工程已验证架构' : 'AI 复核完成（待仿真）', a.engineeringVerified ? 'ok' : 'info')
            : tag(title, a.status === 'verified' ? 'ok' : a.status === 'manual' ? 'info' : 'warn')}
          ${tag(report.markdown.length.toLocaleString('zh-CN') + ' 字')}</div>
        ${a.runId ? btn('run', '源自运行 · 查看各岗推导', a.runId, 'plain mini') : ''}
      </div>
      <p class="subtext">芯片内部功能模块与信号流框图 · 点击模块查看个体模块设计任务书、信号连接和设计边界</p>
      <div class="row"><h2>${h(a.title)}</h2>
        <div class="buttonbar">
          ${btn('openSignalFlowModal', '⚡ 从图纸/模块更新信号流图', '', 'secondary')}
          ${btn('distillArchCards', '✨ 选中段落 → 提炼小型知识卡', '', 'primary')}
          ${btn('editArch', '✎ 编辑架构稿', '', 'secondary')}
          ${pmic && report.verilogA.length
            ? btn('downloadArchVeriloga', '⬇ 下载 Verilog-A 模型 (.va)', String(a.rev), 'secondary') : ''}
          ${pmic && state.collab?.enabled && canEditGoal() ? btn('collabPublishArch', '🌐 同步信号流图给团队', String(a.rev), 'secondary') : ''}
          ${pmic ? `<span data-arch-reconcile>${archReconcileButton(a)}</span>` : ''}
          ${pmic ? btn('reevaluateAllArchs', '🏛 综合历版架构全量重评', String(a.rev), 'secondary') : ''}
          ${btn('newArchEvalFlow', '🧭 架构路线重评', '', 'ghost')}
          ${btn('newArchFlow', '＋ 新一轮系统架构规划', '', 'ghost')}
        </div>
      </div>
      ${a.reason ? `<small class="muted">修订说明　${h(a.reason)}</small>` : ''}
      ${archDraftCount ? `<div class="row hint">已提炼 ${h(archDraftCount)} 张小型知识卡
        ${btn('archDrafts', '查看知识库待核区 →', '', 'mini')}</div>` : ''}
    </header>
    ${sharedArchBanner(local)}
    ${pmic ? archUpdateNotice(a) : ''}
    ${risks.length ? `<aside class="hint attn arch-risks"><b>待验证项与风险边界</b>
        ${pmic && !projectReadOnly() && (versions.length > 1 || a.status !== 'verified')
          ? btn('reevaluateAllArchs', '🏛 综合历版架构全量重评', String(a.rev), 'secondary mini') : ''}
        <ul>${risks.map((risk) => '<li>' + h(risk) + '</li>').join('')}</ul></aside>` : ''}
    <section class="arch-schematic panel">
      ${hasTopology ? `
      ${diagram.html}
      <div id="archBlockInspector" aria-live="polite">${archInspectorHint}</div>` : note('此版架构未附结构化典型应用拓扑')}
    </section>${report.html}`;
  }
  async function initArch() {
    const root = $('archPage'), epoch = projectEpoch, request = ++archRequest, rev = selectedArchRev;
    const current = () => !stopped && page === 'arch' && epoch === projectEpoch &&
      request === archRequest && root.isConnected;
    root.setAttribute('aria-busy', 'true');
    try {
      const data = await get('architecture', rev ? { rev } : {});
      if (!current()) return;
      const a = data.architecture;
      if (data.projectId !== project() || (rev && String(a?.rev) !== rev)) throw Error(projectHint);
      const versions = data.versions?.length ? data.versions : state.architectures;
      const latestRev = data.currentRev || versions?.[0]?.rev;
      let local = a;
      if (a && state.collab?.sharedArchitecture && !projectReadOnly() && latestRev && a.rev !== latestRev) {
        local = (await get('architecture', { rev: latestRev })).architecture;
        if (!current()) return;
      }
      const report = a && renderArchMarkdown(a.cleanMarkdown || a.markdown, true, { topology: a.topology });
      if (pmic && report) report.verilogA = archVerilogA(a.markdown || report.markdown || '');
      const diagram = a?.topology && archDiagramView(a, captureArchDiagram(root), root.pendingBlock);
      root.innerHTML = a ? archReport(a, versions?.length ? versions : [a], report, latestRev, local, diagram) : emptyArch();
      diagram?.mount(root);
      root.architecture = a;
      root.report = report;
      if (a) {
        $('archRevSel').onchange = (event) => {
          selectedArchRev = event.target.value;
          archDraftCount = 0;
          initArch();
        };
        // Preserve the reader selection until the dock has copied it.
        root.querySelector('[data-do=distillArchCards]')?.addEventListener('mousedown', (e) => e.preventDefault());
        if (pmic && diagram?.activeBlockId && $('archBlockInspector')) {
          const block = cleanArchTopology(a.topology).blocks.find((b) => b.id === diagram.activeBlockId);
          if (block) selectArchBlock(block, Boolean(root.pendingBlock));
          delete root.pendingBlock;
        }
      }
      scheduleClamps();
    } catch (e) {
      if (current()) {
        selectedArchRev = '';
        archDraftCount = 0;
        root.innerHTML = note(e.message || '无法读取架构稿', true) + btn('nav', '重新读取项目架构', 'arch');
      }
    } finally {
      if (current()) root.setAttribute('aria-busy', 'false');
    }
  }
  function archConnections(topology, block) {
    const clean = cleanArchTopology(topology);
    const namesById = new Map(clean.blocks.map((b) => [b.id, b.name]));
    return (clean.flows || []).filter((f) => f.from === block.id || f.to === block.id)
      .map((f) => [namesById.get(f.from) || f.from, f.label, namesById.get(f.to) || f.to].filter(Boolean).join(' → '));
  }
  function selectArchBlock(block, scroll = true) {
    const root = $('archPage');
    for (const el of root.querySelectorAll('.arch-svg-block')) {
      const active = el.dataset.key === block?.id;
      el.classList.toggle('is-active', active);
      el.setAttribute('aria-pressed', String(active));
    }
    for (const el of root.querySelectorAll('.arch-svg-flow, .arch-flow-caption')) {
      el.classList.toggle('is-active', [el.dataset.from, el.dataset.to].includes(block?.id));
    }
    const headings = [...root.querySelectorAll('.arch-section')];
    if (!block) {
      for (const heading of headings) heading.classList.remove('is-active');
      $('archBlockInspector').innerHTML = archInspectorHint;
      return;
    }
    const connections = archConnections(root.architecture.topology, block);
    const resolve = archSectionMatcher(root.architecture.topology);
    let match, best = 0;
    for (const heading of headings) {
      const target = resolve(heading.firstElementChild.textContent);
      if (target.match?.id === block.id && target.score > best) {
        match = heading;
        best = target.score;
      }
    }
    const progress = matchModuleProgress(block, { architecture: root.architecture });
    const status = progress.pillSub || moduleProgressLabels[progress.tier];
    const charter = [['定量配额与目标', block.targets], ['上下游接口与扇出边界', block.interface]].filter(([, value]) => value);
    const inspector = $('archBlockInspector'), previous = inspector.querySelector('[data-module-arch-panel]');
    inspector.innerHTML = `<div class="row">
      <div class="hgroup"><h3>${h(block.name)}</h3>
        ${block.phase ? tag(archPhaseLabels[block.phase] || block.phase, 'ok') : ''}
        ${tag(status, progress.tier === 'accepted' ? 'ok' : progress.tier === 'recheck' ? 'warn' : 'info')}</div>
      <div class="buttonbar">
        ${btn('clearArchBlock', '取消选中', '', 'plain mini')}
        ${match ? `<a href="#${h(match.id)}">查看对应章节</a>` : ''}
        ${progress.matchedRun ? btn('run', '查看作业', progress.matchedRun.id, 'mini secondary') : ''}
        ${progress.tier === 'accepted' ? btn('reviewOpen', '查看已接收图纸', progress.materialId, 'mini secondary') : ''}
        ${btn('distillArchBlock', '提炼此模块为小型知识卡', block.id, 'mini secondary')}
        ${btn('designArchModule', designModuleLabel, block.id, 'mini primary')}</div></div>
      <h4>个体模块设计任务书</h4>
      ${block.summary ? `<p>${h(block.summary)}</p>` : ''}
      ${charter.length ? `<dl class="arch-charter-grid">${charter.map(([key, value]) =>
        `<div><dt>${h(key)}</dt><dd>${h(value)}</dd></div>`).join('')}</dl>` : ''}
      <div class="hgroup">${(block.signals || []).map((s) => tag(s, 'info')).join('')}</div>
      ${connections.length ? `<p class="muted tight">${connections.map(h).join('<br>')}</p>` : ''}
      <section class="mod-arch-panel" data-module-arch-panel></section>`;
    showModuleArchPanel(inspector.querySelector('[data-module-arch-panel]'), block, progress, previous);
    for (const heading of headings) heading.classList.toggle('is-active', heading === match);
    if (scroll) $('archBlockInspector').scrollIntoView({ block: 'nearest' });
  }

  async function saveArch(payload, source) {
    const current = guardUI(), pid = project();
    const result = await mutation(payload, (source.dataset.rid ||= uid()));
    if (!current()) return;
    selectedArchRev = result.replayed ? String(result.rev) : '';
    archDraftCount = 0;
    close();
    if (!await refresh(pid, true)) return;
    if (page !== 'arch') nav('arch', { archRev: selectedArchRev });
    else window.scrollTo(0, 0);
    toast((result.replayed ? '已打开先前导入的项目架构 V' : '已存入项目架构 V') + result.rev);
  }
  function editArch(a, markdown) {
    const maxLength = Math.max(96000, markdown.length);
    const form = modal('编辑架构稿 · 基于 V' + a.rev,
      note('保存后新增一个版本，保留历史稿和原有拓扑。可在正文中提供新的 aw-topology 代码块更新框图。') +
      field('标题', 'title', a.title, 160, '', 0, true) +
      field('架构正文 · Markdown', 'markdown', markdown, maxLength, '', 20, true) +
      field('修订说明', 'reason', '', 1000, '简述本次补充的依据或修改的边界', 2),
      '保存为新版本', async (fd, f) => {
        const title = fd.get('title').trim(), text = fd.get('markdown');
        if (!title || !text.trim() || text.length > maxLength) throw Error(`请填写标题及 1～${maxLength} 字的架构正文。`);
        await saveArch({ action: 'saveArchitecture', baseRev: a.rev, title, markdown: text, reason: fd.get('reason').trim(),
          topology: a.topology }, f);
      }, true);
    countField(form.elements.markdown, false);
  }
  function distillArchCards(a, text) {
    if (typeof text === 'object' && text) {
      const block = text;
      text = [block.name, block.phase && '攻关批次：' + block.phase, block.targets && '定量配额与目标：' + block.targets,
        block.interface && '上下游接口与扇出边界：' + block.interface, block.summary,
        block.signals.length && '关联信号：' + block.signals.join(' · '),
        ...archConnections(a.topology, block)].filter(Boolean).join('\n');
    }
    return distillCards({ rev: a.rev, sourceLabel: '项目架构 V' + a.rev }, text);
  }
  function distillCards(source, text = '') {
    const fromRun = !!source.jobId;
    const displayedVersion = () => Number(readerDelivery(source.jobId)?.dataset.resultVersion);
    const label = () => fromRun ? 'AI 作业 · ' + source.jobId + ' V' + source.stepVersion : source.sourceLabel;
    const hint = ' · 划选段落或表格，保留工况和适用范围。提炼结果只存入本项目待核区。';
    $('toast').hidden = true;
    const form = modal('提炼小型知识卡',
      note(label() + hint) +
      field('提炼原文', 'text', text, 16000, '输入或引用 20～16000 字的设计经验', 10, true),
      '提炼并寄入待核区', async (fd, f) => {
        const excerpt = fd.get('text').trim();
        if (Array.from(excerpt).length < 20 || excerpt.length > 16000) throw Error('请保留 20～16000 字的原文。');
        if (fromRun && source.stepVersion !== displayedVersion())
          throw Error('交付版本已变化，请核对当前版本并重新选取原文。');
        const current = guardUI(), pid = project();
        const provenance = fromRun ? { jobId: source.jobId, jobVersion: source.stepVersion, sourceLabel: label() } : source;
        const result = await mutation({ action: 'distillArchitectureCards', text: excerpt, ...provenance },
          (f.dataset.rid ||= uid()));
        if (!current()) return;
        if (!fromRun) archDraftCount = result.count;
        close();
        if (await refresh(pid, true)) toast('已提炼 ' + result.count + ' 张小型知识卡寄入「知识库」待核区');
      }, false, { dockable: true, quoteTarget: 'text', stepId: source.jobId });
    if (!fromRun) form.classList.add('arch-distill');
    else {
      // A poll may advance the reader while the engineer is editing an older excerpt.
      const input = form.elements.text;
      const reset = document.createElement('button');
      reset.type = 'button';
      reset.hidden = true;
      reset.className = 'secondary mini';
      reset.textContent = '清空并改引新版';
      form.querySelector('.quote-tools').append(reset);
      const syncVersion = () => {
        const version = displayedVersion();
        const changed = Number.isInteger(version) && version > 0 && version !== source.stepVersion;
        reset.hidden = !(changed && input.value.trim());
        if (!changed || input.value.trim()) return;
        source.stepVersion = version;
        form.dataset.stepVersion = String(version);
        delete form.dataset.rid;
        $('panelError').textContent = '';
        form.querySelector('.hint').textContent = label() + hint;
      };
      form.dataset.stepVersion = String(source.stepVersion);
      form.addEventListener('readerUpdated', syncVersion);
      input.addEventListener('input', syncVersion);
      reset.addEventListener('mousedown', (event) => event.preventDefault());
      reset.addEventListener('click', () => {
        const delivery = readerDelivery(source.jobId), selection = window.getSelection();
        if (selection?.toString().trim() && delivery?.contains(selection.anchorNode) && delivery.contains(selection.focusNode))
          return quoteSelection('text', true);
        input.value = '';
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
        revealDockContext();
      });
      syncVersion();
    }
    form.elements.text.setSelectionRange(text.length, text.length);
  }
  async function releasePausedRun(r, b) {
    if (!r?.summaryPaused || !r.pausedCheckId || r.pausedCheckRev !== Number(b.dataset.rev) ||
        r.pausedCheckId !== b.dataset.checkId)
      throw Error('汇总步骤已变化，请刷新。');
    const current = guardUI(), pid = project();
    await mutation({ action: 'work', op: 'continueSummary', id: r.pausedCheckId, rev: r.pausedCheckRev,
      note: r.deliveryTarget === 'cards' ? '放行汇总生成小型知识卡，待核实后生效' :
        r.deliveryTarget === 'analysis' ? '放行汇总生成专项分析报告，不自动建卡' :
          '放行汇总生成系统项目架构稿，待验证风险保留在专章', confirmed: true }, (b.dataset.rid ||= uid()));
    if (!current() || !await refresh(pid, true)) return;
    toast('已放行汇总，请在「AI 作业」查看进度。');
  }

  function specsPage() {
    const actions = (pmic ? '' : btn('goal', specGoalLabel(), '', 'secondary')) +
      btn('archiveProject', projectReadOnly() ? '结项归档已退出的只读副本' : '项目管理与结项归档…', '', 'secondary') +
      (canProposeKnowledge() ? btn('teamProposalNew', '＋ 提报项目规格', 'specs', 'secondary') : '') +
      btn('importDocCards', '📄 从规格书提炼硬边界与指标', '', 'secondary') + btn('newSpecCard', '＋ 新增规格或硬边界', '', 'primary');
    return heading('目标与规格',
      '管理当前芯片项目的长期目标、不可越过的硬边界规则、定量电气规格与立项待拍板项，作为后续电路设计与仿真验收的硬判据（不混入跨项目经验知识库）。', actions) +
      proposalPanel('specs') +
      `<div class="specs-top-band" id="specsTopBand">${goalPanel()}${specOverviewPanel()}</div>
      <section class="panel specs-deck-panel">
        <div class="filters" id="specCatFilters" data-filter-label="类别" role="group" aria-label="规格类别"></div>
        <div class="tools-row">
          <input id="specLookup" type="search" aria-label="检索规格" maxlength="200" placeholder="检索参数名、限值、工况、页码或编号" value="${h(specSearch)}">
        </div>
        <div class="row spec-toolbar">
          <div class="filters" id="specFilters" data-filter-label="状态" role="group" aria-label="规格状态"></div>
          <div class="hgroup spec-toolbar-actions"><span id="specBatchTrigger"></span>
            ${btn('toggleAllSpecs', specToggleLabel(), '', 'mini secondary', 'id="specToggleAll" aria-controls="specTiles"')}</div>
        </div>
        <div id="specBatchBar"></div>
        <div class="cv-list" id="specTiles"></div>
      </section>`;
  }
  const matchesStatus = (c, key) =>
    key === 'all' || (c.state === 'retired' ? 'retired' : c.stale ? 'stale' : c.state) === key;
  function statusFilters(candidates, selected, action) {
    const flags = { all: '全部', active: '现行', draft: '待核', stale: '需复查', retired: '已撤回' };
    return Object.entries(flags).map(([k, n]) =>
      filterChip(action, n, candidates.filter((x) => matchesStatus(x, k)).length, k, selected),
    ).join('');
  }
  function filterChip(action, label, count, key, selected) {
    return btn(action, label + ' ' + count, key, key === selected ? 'sel' : '',
      'aria-pressed="' + (key === selected) + '"' + (pmic && !count ? ' data-empty="true"' : ''));
  }
  // PMIC audits are tied to a project, a partition and the exact revisions that were checked.
  const batchPart = (c) => isSpecBaselineCard(c) ? 'specs' : 'memory:' + cardLibrary(c);
  const activeBatchPart = () => page === 'specs' ? 'specs' : page === 'memory' && !inArchive() ? 'memory:' + libraryFilter : '';
  const batchScope = (key) => key === 'specs' ? { pmicModule: 'specs', library: 'project' } :
    { pmicModule: 'memory', library: key.split(':')[1] };
  const pendingAudit = (c) => c && c.state !== 'retired' && (c.state === 'draft' || c.stale);
  const batchReadOnly = (library) => library !== 'personal' && projectReadOnly();
  const canShareBatch = (library) => library === 'project' && state.collab?.enabled && canApproveKnowledge();
  const effectiveCardRefs = (c) => (pmic && c?.effectiveRefs) || c?.refs || [];
  const batchPinSignature = (c) => JSON.stringify([
    (c?.refs || []).map(({ id, rev }) => [id, rev]),
    effectiveCardRefs(c).map(({ id, rev }) => {
      const target = card(id);
      return [id, rev, target?.rev, target?.state, !!target?.stale];
    }),
  ]);
  const staleBatchPin = (c) => effectiveCardRefs(c).some((ref) => {
    const target = card(ref.id);
    return !target || target.state !== 'active' || target.stale || target.rev !== ref.rev;
  });
  const canBatchAdopt = (c, item) => c && item?.verdict === 'clean' && item.adoptable &&
    !staleBatchPin(c) && cardWritable(c) && (cardLibrary(c) === 'personal' || canApproveKnowledge());
  function batchItemValid(c, item, key) {
    if (!pendingAudit(c) || batchPart(c) !== key || c.rev !== item.rev || Boolean(c.stale) !== item.stale) return false;
    // A stale upstream reference may itself be the diagnostic returned by the analyzer.
    if (item.pins !== batchPinSignature(c) || (item.verdict !== 'needs_detail' && staleBatchPin(c))) return false;
    if (item.verdict === 'merge') {
      const merge = item.combined, target = merge?.targetId && card(merge.targetId);
      if (!target || target.state !== 'active' || target.stale || batchPart(target) !== key ||
          target.rev !== merge.targetRev || target.code !== merge.targetCode) return false;
    }
    return true;
  }
  function currentBatchItem(c) {
    if (!c) return;
    const key = batchPart(c), item = batchAudits.get(key)?.byId.get(c.id);
    if (item && batchItemValid(c, item, key)) return item;
  }
  function pruneBatch(key, batch) {
    if (!canShareBatch(batchScope(key).library)) batch.shareAdopted = false;
    for (const [id, item] of batch.byId) {
      const c = card(id);
      if (!batchItemValid(c, item, key)) {
        batch.byId.delete(id);
        batch.selected.delete(id);
      } else if (!canBatchAdopt(c, item)) batch.selected.delete(id);
    }
  }
  function batchKindChange(c, item) {
    if (!item.suggestedKind || item.suggestedKind === c.kind) return '';
    return (isSpecBaselineCard(c) ? specKinds : knowledgeKinds)[item.suggestedKind] || kindLabel({ kind: item.suggestedKind });
  }
  function batchBadge(c, item) {
    if (!item) return '';
    if (item.verdict === 'merge') return tag('建议融合 → ' + (item.combined?.targetCode || ''), 'info batch-verdict');
    if (item.verdict === 'conflict') return tag('存在冲突', 'issue batch-verdict');
    if (item.verdict === 'needs_detail') return tag('需补细节', 'warn batch-verdict');
    const label = batchKindChange(c, item);
    return tag('查重通过', 'ok batch-verdict') + (label ? tag('建议 ' + label, 'info') : '');
  }
  function batchCheckbox(c, item) {
    if (!item) return '';
    const eligible = canBatchAdopt(c, item);
    const batch = batchAudits.get(batchPart(c));
    return `<label class="batch-check-cell"><input type="checkbox" class="batch-card-check" data-batch-select="${h(c.id)}"
      aria-label="勾选批量采纳 ${h(c.code)}" ${eligible && batch.selected.has(c.id) ? 'checked' : ''} ${!eligible || batch.busy || batch.adopting ? 'disabled' : ''}></label>`;
  }
  function batchDetail(c, item) {
    const label = batchKindChange(c, item);
    const extra = (item.suggestedTags || []).filter((t) => !c.tags.includes(t));
    const merge = item.verdict === 'merge' && item.combined?.targetId && !batchReadOnly(cardLibrary(c));
    return `<div class="batch-audit-detail">
      <div>${h(item.summary)}</div>
      ${staleBatchPin(c) ? note('引用的上游卡片已更新、缺失或非现行。请重新核对引用版次后再验核，当前无法批量采纳。', true) : ''}
      ${label ? '<div>建议分类　' + h(label) + '</div>' : ''}
      ${extra.length ? '<div>补充标签　' + h(extra.join(' · ')) + '</div>' : ''}
      ${auditQuestions(item)}
      ${merge ? btn('openBatchMerge', '预览并融合升版至 ' + item.combined.targetCode, c.id, 'mini primary') : ''}
    </div>`;
  }
  function batchChoices(batch, key) {
    const shown = filteredBatchIds.get(key);
    return [...batch.byId.values()].filter((item) =>
      (!shown || shown.has(item.id)) && canBatchAdopt(card(item.id), item)).map((item) => item.id);
  }
  function batchBar(key, batch) {
    if (!batch?.byId.size) return '';
    const searching = pendingBatchSearch.has(key);
    const { library } = batchScope(key);
    const engine = library === 'personal' || batch.source === 'template' ? '本机工程规则' : batch.engine || 'AI';
    const counts = { clean: 0, merge: 0, conflict: 0, needs_detail: 0 };
    for (const item of batch.byId.values()) counts[item.verdict]++;
    const disabled = searching || batch.busy || batch.adopting ? 'disabled' : '';
    const visible = new Set([...document.querySelectorAll('#content .spec-index-card')].map((el) => el.dataset.card));
    const hidden = [...batch.byId.keys()].filter((id) => !visible.has(id));
    const summary = `<div class="row">
      <strong role="status">批量验核完成（${h(engine)}）：可采纳 ${counts.clean} 条 · 建议融合 ${counts.merge} 条 · 存在冲突 ${counts.conflict} 条 · 需补细节 ${counts.needs_detail} 条</strong>
      ${btn('clearBatchAudit', '收起验核结果', key, 'plain mini', disabled)}</div>` +
      (hidden.length ? note(`当前列表未显示本批中的 ${hidden.length} 条，其中已勾选 ${hidden.filter((id) => batch.selected.has(id)).length} 条。请核对筛选条件或加载更多卡片。`) : '');
    if (library === 'project' && !canApproveKnowledge())
      return summary + note('当前协同席位为提报模式，查重结果仅供核对；采纳为项目现行需负责人或架构席位，或点开单卡提报提案。');
    const choices = batchChoices(batch, key);
    if (!choices.length) return summary;
    const count = batch.selected.size;
    return summary + `<div class="hgroup batch-controls">
      ${btn('batchSelectAll', count === choices.length ? '取消全选' : '全选可采纳项', key, 'mini ghost', disabled)}
      <label><input type="checkbox" data-batch-apply-suggested="${key}" ${batch.applySuggested ? 'checked' : ''} ${disabled}>同步应用建议分类与补充标签</label>
      ${canShareBatch(library) ? `<label><input type="checkbox" data-batch-share-adopted="${key}" ${batch.shareAdopted ? 'checked' : ''} ${disabled}>采纳后一并共享给团队成员</label>` : ''}
      <input type="text" data-batch-reason="${key}" aria-label="统一采纳理由" maxlength="1000" value="${h(batch.reason)}" placeholder="统一采纳理由" ${disabled}>
      ${btn('batchAdoptSelected', '✅ 一键采纳已选 ' + count + ' 条为现行', key, 'primary mini', count ? disabled : 'disabled')}
    </div>`;
  }
  function pendingBatchCards(key) {
    const shown = filteredBatchIds.get(key);
    return state.cards.filter((c) => pendingAudit(c) && batchPart(c) === key && (!shown || shown.has(c.id)));
  }
  function renderBatchTools(key) {
    const batch = batchAudits.get(key);
    const searching = pendingBatchSearch.has(key);
    const { pmicModule, library } = batchScope(key);
    const prefix = key === 'specs' ? 'specBatch' : 'memBatch';
    const n = pendingBatchCards(key).length, local = library === 'personal';
    const label = batch?.busy ? '正在批量分类与查重…' :
      (local ? '⚡ 本机' : '✦ AI ') + '批量分类与查重验核（' + (n > 24 ? '前 24 / 共 ' : '') + n + ' 条）';
    const trigger = $(prefix + 'Trigger');
    if (!trigger) return;
    const filtered = $(key === 'specs' ? 'specTiles' : 'tiles').dataset.filteredCount || 0;
    const scope = `<span class="batch-scope" title="仅验核当前筛选中的待核卡，每批最多 24 条">当前筛选 ${h(filtered)} 条 / 其中待核 ${n} 条</span>`;
    const shown = filteredBatchIds.get(key);
    if (batch && shown && !searching) for (const id of batch.selected) if (!shown.has(id)) batch.selected.delete(id);
    trigger.innerHTML = n || batch?.busy ? scope + btn('batchAnalyzeCards', label, pmicModule, 'mini secondary',
      (local ? 'title="100% 本机离线查重，不调用模型，内容不外发" ' : '') +
      (searching || batch?.busy || batch?.adopting ? 'disabled' : '')) : '';
    const bar = $(prefix + 'Bar');
    const activeInput = document.activeElement;
    const next = document.createElement('template');
    next.innerHTML = batchBar(key, batch);
    const replacement = next.content.querySelector('[data-batch-reason]');
    if (bar.contains(activeInput) && activeInput.dataset.batchReason === key && replacement && !replacement.disabled) {
      // Moving within the document preserves the live IME composition and selection.
      const previous = [...bar.childNodes];
      bar.append(next.content);
      if (replacement.parentElement.moveBefore) {
        replacement.parentElement.moveBefore(activeInput, replacement);
        replacement.remove();
      } else {
        replacement.replaceWith(activeInput);
        activeInput.focus({ preventScroll: true });
      }
      previous.forEach((node) => node.remove());
    } else bar.replaceChildren(next.content);
    for (const input of document.querySelectorAll('#content [data-batch-select]')) {
      const id = input.dataset.batchSelect, c = card(id);
      const eligible = canBatchAdopt(c, currentBatchItem(c));
      input.disabled = searching || !eligible || !!(batch?.busy || batch?.adopting);
      input.checked = !!(eligible && batch?.selected.has(id));
    }
  }
  function refreshBatchDeck(key) {
    if (key === activeBatchPart()) return key === 'specs' ? listSpecs() : listCards();
  }
  async function batchAnalyzeCards(module) {
    const key = activeBatchPart();
    const searching = pendingBatchSearch.has(key);
    if (searching || !key || module !== batchScope(key).pmicModule) return;
    const batch = batchAudits.get(key) || {
      byId: new Map(), selected: new Set(), applySuggested: true, reason: batchReason, busy: false, adopting: false,
    };
    if (batch.busy || batch.adopting) return;
    const pending = pendingBatchCards(key);
    if (!pending.length) return;
    // Filter before pagination, then prioritize the cards already on screen.
    if (pending.length > 24) {
      const visible = new Set([...document.querySelectorAll('#content .spec-index-card')].map((el) => el.dataset.card));
      pending.sort((a, b) => Number(visible.has(b.id)) - Number(visible.has(a.id)));
    }
    const atRequest = new Map(pending.slice(0, 24).map((c) => [c.id, {
      stale: Boolean(c.stale), pins: batchPinSignature(c),
    }]));
    const cardIds = [...atRequest.keys()];
    batch.busy = true;
    batchAudits.set(key, batch);
    renderBatchTools(key);
    try {
      const result = await post({ action: 'batchAnalyzeKnowledge', projectId: project(), cardIds, ...batchScope(key) });
      if (batchAudits.get(key) !== batch) return;
      if (!Array.isArray(result.items) || result.items.length !== cardIds.length ||
          new Set(result.items.map((item) => item.id)).size !== cardIds.length ||
          result.items.some((item) => !cardIds.includes(item.id) ||
          !['clean', 'conflict', 'needs_detail', 'merge'].includes(item.verdict)))
        throw Error('批量验核结果不完整，请重新验核。');
      batch.engine = result.engine;
      batch.source = result.source;
      batch.shareAdopted = false; // Sharing consent applies only to the reviewed selection.
      batch.byId = new Map(result.items.map((item) => [item.id, { ...item, ...atRequest.get(item.id) }]));
      pruneBatch(key, batch);
      batch.selected = new Set(batchChoices(batch, key));
      // The engineer may have switched libraries while the analysis was running.
      const { all: allOpen, exceptions } = key === 'specs' ?
        { all: expandAllSpecs, exceptions: specExpandExceptions } : memDeck(batchScope(key).library);
      for (const item of batch.byId.values()) {
        if (item.verdict === 'clean') continue;
        if (allOpen) exceptions.delete(item.id);
        else exceptions.add(item.id);
      }
      if (!batch.byId.size && activeBatchPart() === key) toast('待核卡已变化，请重新验核。', true);
    } finally {
      batch.busy = false;
      if (batchAudits.get(key) === batch && key === activeBatchPart()) {
        // Release the toolbar before a filtered search which can fail or be superseded.
        renderBatchTools(key);
        await refreshBatchDeck(key);
      }
    }
  }
  function updateBatchSelection(key, id, checked) {
    const batch = batchAudits.get(key);
    if (key !== activeBatchPart() || !batch || batch.busy || batch.adopting) return;
    const choices = batchChoices(batch, key);
    if (!id) batch.selected = new Set(batch.selected.size === choices.length ? [] : choices);
    else if (checked && choices.includes(id)) batch.selected.add(id);
    else batch.selected.delete(id);
    renderBatchTools(key);
  }
  async function batchAdoptSelected(key) {
    const batch = batchAudits.get(key);
    if (key !== activeBatchPart() || !batch || batch.busy || batch.adopting || !batch.selected.size) return;
    if (batchReadOnly(batchScope(key).library)) return tell(readOnlyHint);
    const { applySuggested } = batch;
    const items = [...batch.selected].map((id) => {
      const c = card(id), item = currentBatchItem(c);
      if (!canBatchAdopt(c, item) || batchPart(c) !== key) throw Error('知识卡版本或权限已变化，请重新验核。');
      return { id, rev: c.rev, applySuggested,
        ...(applySuggested ? { suggestedKind: item.suggestedKind, suggestedTags: item.suggestedTags } : {}) };
    });
    const data = { action: 'batchAdoptCards', ...batchScope(key), items, reason: batch.reason.trim() || batchReason };
    if (batch.shareAdopted && canShareBatch(data.library)) data.shareAdopted = true;
    // A lost receipt must be retried with the same requestId, unless the submitted payload changed.
    const signature = JSON.stringify(data);
    if (signature !== batch.signature) {
      batch.signature = signature;
      batch.rid = uid();
    }
    batch.adopting = true;
    renderBatchTools(key);
    try {
      const result = await mutation(data, batch.rid);
      if (batchAudits.get(key) !== batch) return;
      batch.shareAdopted = false;
      for (const { id } of items) {
        batch.byId.delete(id);
        batch.selected.delete(id);
      }
      await refresh(project(), true);
      if (batchAudits.get(key) === batch) {
        let sharing = '';
        if (data.shareAdopted && result.queuedCount > 0)
          sharing = `${result.sharedCount ? `共享 ${result.sharedCount} 条，` : ''}已入队待主机同步 ${result.queuedCount} 条，跳过 ${result.shareSkippedCount} 条。`;
        else if (data.shareAdopted && result.sharedCount != null)
          sharing = `共享 ${result.sharedCount} 条，跳过 ${result.shareSkippedCount} 条。`;
        toast('已批量采纳 ' + result.adoptedCount + ' 条为现行。' + sharing);
      }
    } finally {
      batch.adopting = false;
      if (batchAudits.get(key) === batch && activeBatchPart() === key) renderBatchTools(key);
    }
  }
  async function openBatchMerge(id) {
    const sourceDraft = card(id), item = currentBatchItem(sourceDraft);
    const merge = item?.combined, target = merge && card(merge.targetId);
    const changed = '待核卡或拟融合的现行卡已变化，请重新查重。';
    if (batchReadOnly(cardLibrary(sourceDraft))) return tell(readOnlyHint);
    if (item?.verdict !== 'merge' || !target) return tell(changed);
    if (!cardWritable(target) && !canProposeChange(target)) return tell('当前席位不能修订这条现行卡。');
    if (pmic && isLocalOnlyCard(sourceDraft) &&
        (target.shared || (cardLibrary(target) === 'project' && state.collab?.enabled && !canApproveKnowledge())))
      return tell('待核卡含仅限本机保密资料，不能融合至共享知识或发起协同提案。');
    // The list contains excerpts. Load the full target so its original source and references survive the revision.
    const current = guardUI(true);
    const latest = (await get('history', { id: target.id })).history.at(-1);
    if (!current() || activeBatchPart() !== batchPart(sourceDraft)) return;
    const head = card(target.id);
    if (batchReadOnly(cardLibrary(head)) || currentBatchItem(card(id)) !== item || !head || head.rev !== target.rev || head.stale ||
        head.state !== 'active' || latest?.id !== target.id || latest.rev !== head.rev || latest.state !== 'active' || latest.stale)
      return tell(changed);
    const editor = isSpecBaselineCard(head) ? specEditor : cardEditor;
    editor({ ...head, ...latest, shared: head.shared, library: cardLibrary(head) }, { prefillMerge: merge, sourceDraft });
  }
  function deckColumns(rows, renderTile) {
    const columns = singleSpecColumn() ? [[]] : [[], []];
    rows.forEach((c, i) => columns[i % columns.length].push(renderTile(c, i)));
    return `<div class="spec-deck-cols">${columns.map((col) => `<div class="spec-deck-col">${col.join('')}</div>`).join('')}</div>`;
  }
  function cardPreview(c) {
    const excerpt = c.excerpt !== c.title ? c.excerpt : '';
    const parts = [c.scope, excerpt].filter(Boolean).flatMap((text) => text.split(/[。；\n]+/))
      .map((text) => text.trim()).filter(Boolean);
    return parts.find((text) => /\d\s*(?:[μµmunpkMG]?(?:V|A|W|F|Hz|Ω|s)|℃|°|%|~|～|±)|[≤≥<>]/i.test(text)) || parts[0] || '';
  }
  function indexHeader(c, { action, key = c.id, bodyId, open, category, badges, checkbox = '', classification = '' }) {
    const preview = pmic && action !== 'toggleArchiveCard' ? cardPreview(c) : '';
    return `<div class="spec-index-top">${checkbox}
      <button type="button" class="spec-index-head" data-do="${action}" data-key="${h(key)}"
          aria-expanded="${open}" aria-controls="${h(bodyId)}">
        <span class="spec-file-no mono">${h(c.code)} · R${h(c.rev)}</span>
        ${tag(category, 'spec-kind')}
        <span class="spec-index-copy"><span class="spec-index-title">${h(c.title)}</span>
          ${preview ? `<span class="spec-index-preview" title="${h(preview)}">${h(preview)}</span>` : ''}${classification}</span>
        <span class="spec-index-status">${badges}<i class="spec-chevron" aria-hidden="true">▾</i></span>
      </button></div>`;
  }
  const specTile = (c, index) => deckTile(c, index, true);
  const memTile = (c, index) => deckTile(c, index, false);
  function deckTile(c, index, spec) {
    const open = spec ? isSpecCardOpen(c.id) : isMemCardOpen(c.id);
    const writable = cardWritable(c) && c.state !== 'retired';
    const category = spec && { rule: '硬边界', target: '指标', question: '待拍板', note: '备注' }[c.kind] || kindLabel(c);
    const bodyId = (spec ? 'spec-body-' : 'mem-body-') + index;
    const audit = currentBatchItem(c);
    const badges = batchBadge(c, audit) +
      ((c.pinned || (spec && fixedBasis(c))) && c.state === 'active' ? tag(spec ? '常驻' : '固定', 'ok') : '') +
      (c.shared ? tag('共享', 'info') : '') + statusCard(c);
    const tags = spec ? c.tags.filter((t) => t !== '规格基线').slice(0, 4) : c.tags;
    const experience = pmic && !spec && cardLibrary(c) === 'project';
    const checklist = experience && isPmicChecklistCard(c);
    const classification = experience ? `<span class="pmic-card-classification">
      ${checklist ? tag('模块注意事项', 'warn') : tag('通用设计知识', 'ok')}
      ${inferPmicModules(c).slice(0, 2).map((m) => tag(m, 'info')).join('')}</span>` : '';
    const promote = experience && !checklist && c.state === 'active' && !c.stale && !isLocalOnlyCard(c);
    return `<article class="tile spec-index-card${open ? ' is-open' : ''}${c.stale ? ' stale' : ''}"
        data-card="${h(c.id)}" data-kind="${h(c.kind)}" data-state="${h(c.state)}" data-library="${cardLibrary(c)}" style="order:${index}">
      ${indexHeader(c, { action: spec ? 'toggleSpecCard' : 'toggleMemCard', bodyId, open, category, badges,
        checkbox: batchCheckbox(c, audit), classification })}
      <div class="spec-index-body" id="${bodyId}"${open ? '' : ' hidden'}>
        ${team.cardFlag(c)}
        ${audit ? batchDetail(c, audit) : ''}
        ${c.title !== c.excerpt ? clamp(c.excerpt, 'excerpt:' + c.id + ':' + c.rev, 5, 'p', 'excerpt') : ''}
        ${c.scope ? '<div class="muted tight">适用　' + h(short(c.scope, 140)) + '</div>' : ''}
        ${!spec && c.source ? '<div class="muted tight">来源　' + h(short(c.source, 100)) + '</div>' : ''}
        <div class="tail">${h(smallDate(c.at))}${tags.map((v) => tag(v)).join('')}
          ${absorbButton(c, promote)}${spec ? '' : promoteButton(c)}${btn('card', '详情与版本', c.id, 'mini ghost')}${lineageButton(c)}
          ${!spec && canDistillNote(c) ? btn('distill', '整理', c.id, 'mini ghost') : ''}
          ${canProposeChange(c) ? btn('proposeCardEdit', '提议修订', c.id, 'mini secondary') : ''}
          ${writable ? btn('edit', c.stale ? '重验修订' : c.state === 'draft' ? '核对' : '修订', c.id, c.stale || c.state === 'draft' ? 'mini primary' : 'mini secondary') : ''}
          ${writable ? btn('retire', '撤回', c.id, 'mini ghost', 'data-rev="' + h(c.rev) + '"') : ''}
        </div>
      </div>
    </article>`;
  }
  function setSpecCardOpen(head, open) {
    const tile = head.closest('.spec-index-card');
    tile.classList.toggle('is-open', open);
    head.setAttribute('aria-expanded', String(open));
    tile.querySelector('.spec-index-body').hidden = !open;
  }
  function toggleDeckCard(key, head, exceptions) {
    if (exceptions && !exceptions.delete(key)) exceptions.add(key);
    setSpecCardOpen(head, head.getAttribute('aria-expanded') !== 'true');
    scheduleClamps();
  }
  function toggleAllDeckCards(container, button, open) {
    button.textContent = open ? '叠放收起' : '展开全部';
    button.setAttribute('aria-expanded', String(open));
    for (const head of container.querySelectorAll('.spec-index-head')) setSpecCardOpen(head, open);
    scheduleClamps();
  }
  const narrowSpecs = window.matchMedia?.('(max-width: 920px)');
  const singleSpecColumn = () => (window.innerWidth <= 920 || narrowSpecs?.matches) &&
    !CSS.supports?.('reading-flow', 'flex-visual');
  // Older browsers need DOM order as well as visual order when the columns stack.
  if (pmic) narrowSpecs?.addEventListener('change', () => {
    const single = singleSpecColumn();
    for (const deck of document.querySelectorAll('#content .spec-deck-cols')) {
      if ((deck.children.length === 1) === single) continue;
      const active = deck.contains(document.activeElement) && document.activeElement;
      const cards = [...deck.querySelectorAll('.spec-index-card')].sort((a, b) => a.style.order - b.style.order);
      const columns = Array.from({ length: single ? 1 : 2 }, () => {
        const col = document.createElement('div');
        col.className = 'spec-deck-col';
        return col;
      });
      cards.forEach((tile, i) => columns[i % columns.length].append(tile));
      deck.replaceChildren(...columns);
      if (active) active.focus({ preventScroll: true });
      scheduleClamps();
    }
  });
  function searchError(error) {
    // A search belongs to the page even if an unrelated dialog has since opened.
    toast(error.message, true);
  }
  function restoreBatchTools(key) {
    // A failed search leaves the previous list and its selection on screen.
    if (pendingBatchSearch?.delete(key)) renderBatchTools(key);
  }
  async function listSpecs(retried = false) {
    const target = $('specTiles');
    if (!target) return;
    const q = specSearch.trim().toLowerCase();
    const reqId = ++specSearchReq, epoch = projectEpoch, snapVersion = state.version;
    let ids;
    if (q) {
      const current = () => !stopped && reqId === specSearchReq && epoch === projectEpoch &&
        target === $('specTiles') && q === specSearch.trim().toLowerCase();
      const data = await get('search', { q }).catch((e) => { if (current()) searchError(e); });
      if (!current()) return;
      if (!data || (data.version !== undefined && data.version !== state.version)) {
        if (data?.version > state.version) await refresh(project(), true, true);
        else if (data && !retried && state.version !== snapVersion) return listSpecs(true);
        if (current()) restoreBatchTools('specs');
        return;
      }
      ids = new Set(data.ids);
    }
    // A background refresh can advance the card heads without remounting the list.
    let candidates = state.cards.filter((c) => isSpecBaselineCard(c) && (!ids || ids.has(c.id)));
    const relevant = candidates.filter((c) => matchesStatus(c, specFilter));
    const categories = { '': '全部基线', ...specCategories };
    if (specKind === 'note' || relevant.some((c) => c.kind === 'note')) categories.note = specKinds.note;
    $('specCatFilters').innerHTML = Object.entries(categories).map(([k, label]) => {
      const count = k ? relevant.filter((c) => c.kind === k).length : relevant.length;
      return filterChip('specKindFilter', label, count, k, specKind);
    }).join('');
    if (specKind) candidates = candidates.filter((c) => c.kind === specKind);
    $('specFilters').innerHTML = statusFilters(candidates, specFilter, 'specFilter');
    const shown = candidates.filter((c) => matchesStatus(c, specFilter));
    filteredBatchIds.set('specs', new Set(shown.map((c) => c.id)));
    $('specToggleAll').textContent = specToggleLabel();
    $('specToggleAll').disabled = !shown.length;
    target.innerHTML = shown.length
      ? deckColumns(shown.slice(0, specLimit), specTile)
      : empty('没有符合条件的规格或硬边界', '调整筛选，或新增条目、从规格书提炼指标。');
    target.dataset.filteredCount = shown.length;
    pendingBatchSearch.delete('specs');
    renderBatchTools('specs');
    if (shown.length > specLimit) target.insertAdjacentHTML('beforeend', btn('specMore', '再显示 32 条'));
  }
  function libraryTabs() {
    const counts = { project: 0, personal: 0, archive: state.archiveStats?.archiveCount || 0 };
    for (const c of state.cards) if (isKnowledgeBaseCard(c)) counts[cardLibrary(c)]++;
    const labels = { project: '本项目模块经验', personal: '本人跨项目知识', archive: '历史结项存档' };
    const buttons = Object.entries(labels).map(([key, label]) =>
      filterChip('libFilter', label, counts[key], key, libraryFilter)).join('');
    return `<div class="filters" id="libraryFilters" role="group" aria-label="知识分区">${buttons}</div>`;
  }
  let pdkRegistryOpen = false, memPdkFilter = '';
  let memRoleFilter = '', memModuleFilter = '';
  // Keep the order, weights and word boundaries in sync with the PMIC context builder.
  const PMIC_MODULE_WORDS = {
    基准与偏置: '基准 带隙 偏置 参考电压 参考源 温漂 曲率 修调 简并 bandgap bgr vref vfb_eq ptat ctat ibias',
    环路与调制: '环路 补偿 误差放大 调制 斜坡 零点 极点 相位裕度 增益裕度 穿越频率 纹波 瞬态 前馈 分压 反馈网络 cot pwm pfm dcs loop ea cff vfb',
    功率与滤波: '功率管 开关管 功率级 功率回路 栅极 驱动 死区 自举 导通电阻 电感 滤波 续流 效率 压差 半桥 占空比 ron rds fet mosfet sw lc cout cin bootstrap dcr',
    保护与时序: '保护 限流 过流 过压 欠压 过温 热关断 短路 打嗝 软启动 使能 上电 掉电 时序 开漏 上拉 监测窗口 迟滞 uvlo ocp ovp otp scp pg pgood en tss ilim ilimn',
    版图与寄生: '版图 布局 布线 匹配 共心 护环 隔离 寄生 金属 过孔 电迁移 压降 热阻 封装 走线 功率地 layout floorplan drc lvs erc pex ir-drop irdrop',
    架构与接口: '总体架构 系统架构 电源树 电源轨 多相 均流 总线 寄存器 引脚映射 状态机 i2c spi pmbus',
  };
  const PMIC_MODULE_DOMAINS = Object.keys(PMIC_MODULE_WORDS);
  const modulePatterns = pmic && PMIC_MODULE_DOMAINS.map((name) => PMIC_MODULE_WORDS[name].split(' ').map((word) =>
    new RegExp(/^[a-z]/.test(word) ? '(^|[^a-z0-9])' + word + '($|[^a-z0-9])' : word)));
  function inferPmicModules({ title = '', body, excerpt = '', scope = '', tags = [] }) {
    const normalized = tags.map((t) => t.normalize('NFKC').trim());
    const explicit = PMIC_MODULE_DOMAINS.filter((m) => normalized.includes('模块:' + m));
    if (explicit.length) return explicit;
    const primary = (title + ' ' + normalized.join(' ')).normalize('NFKC').toLowerCase();
    const secondary = (scope + ' ' + (body ?? excerpt)).normalize('NFKC').toLowerCase();
    const scored = PMIC_MODULE_DOMAINS.map((name, i) => {
      let score = 0;
      for (const pattern of modulePatterns[i]) {
        if (pattern.test(primary)) score += 3;
        if (pattern.test(secondary)) score++;
      }
      return { name, score };
    }).sort((a, b) => b.score - a.score);
    return scored.slice(0, 2).filter(({ score }) => score >= Math.max(2, scored[0].score * 0.6)).map(({ name }) => name);
  }
  function isPmicChecklistCard(c) {
    return ['rule', 'note'].includes(c.kind) || (c.tags || []).some((t) => t === '注意事项' || t === '模块检查单');
  }
  function isLocalOnlyCard(c) {
    const local = localPdkTags();
    const restricted = (t) => t === 'NDA:仅本机' || (isPdkTag(t) && local.has(pdkTagKey(t)));
    return c.localOnly || c.tags?.some(restricted) || (pmic && c.provenanceTags?.some(restricted));
  }
  function filterProjectKnowledge(cards) {
    const roles = { '': '全部', mechanism: '通用设计知识', checklist: '模块注意事项' };
    const roleCounts = { '': 0, mechanism: 0, checklist: 0 };
    const modules = new Map([['', 0], ...PMIC_MODULE_DOMAINS.map((m) => [m, 0]), ['unclassified', 0]]);
    const shown = cards.filter((c) => {
      const role = isPmicChecklistCard(c) ? 'checklist' : 'mechanism';
      const domains = inferPmicModules(c);
      if (!domains.length) domains.push('unclassified');
      const byRole = !memRoleFilter || memRoleFilter === role;
      const byModule = !memModuleFilter || domains.includes(memModuleFilter);
      // Count the choices in each group with the other filters applied.
      if ((!kind || kind === c.kind) && matchesStatus(c, filter)) {
        if (byModule) {
          roleCounts['']++;
          roleCounts[role]++;
        }
        if (byRole) {
          modules.set('', modules.get('') + 1);
          for (const m of domains) modules.set(m, modules.get(m) + 1);
        }
      }
      return byRole && byModule;
    });
    $('memRoleFilters').innerHTML = Object.entries(roles).map(([key, label]) =>
      filterChip('memRoleFilter', label, roleCounts[key], key, memRoleFilter)).join('');
    $('memModuleFilters').innerHTML = [...modules].filter(([key, n]) => !key || n || key === memModuleFilter)
      .map(([key, n]) => filterChip('memModuleFilter', key === 'unclassified' ? '未归类' : key || '全部模块',
        n, key, memModuleFilter)).join('');
    return shown;
  }
  function moduleChecklistGroups() {
    if (!pmic || libraryFilter !== 'project' || projectReadOnly() || !canApproveKnowledge()) return [];
    const groups = new Map(PMIC_MODULE_DOMAINS.map((m) => [m, 0]));
    for (const c of state.cards) {
      if (!isProjectExperience(c) || c.state === 'retired' || !isPmicChecklistCard(c) || !cardWritable(c)) continue;
      if (c.pending || (c.peerReadOnly && state.collab?.enabled && !state.collab.me?.isHost)) continue;
      for (const m of inferPmicModules(c)) groups.set(m, groups.get(m) + 1);
    }
    return [...groups].filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1]);
  }
  function openCompactChecklists() {
    const groups = moduleChecklistGroups();
    if (!groups.length) return toast('当前没有可合并的同模块注意事项。');
    const selected = groups.some(([m]) => m === memModuleFilter) ? memModuleFilter : groups[0][0];
    let preview, request = 0;
    const form = modal('合并同模块注意事项',
      `<label class="form-group"><span>功能模块</span><select name="moduleDomain" id="compactModuleSelect">
        ${groups.map(([m, n]) => option(m, m + ' · ' + n + ' 条', selected)).join('')}</select></label>
        <section id="compactPreviewBox" class="stack compact" aria-live="polite"></section>`,
      '确认合并瘦身', async (fd, f) => {
        const moduleDomain = fd.get('moduleDomain');
        if (!preview || preview.moduleDomain !== moduleDomain) throw Error('请先核对当前模块的合并预览。');
        await mutation({ action: 'compactModuleChecklists', moduleDomain, cardIds: preview.sourceIds,
          expectedRevs: preview.expectedRevs, dryRun: false, confirmed: true }, (f.dataset.rid ||= uid()));
        close();
        await refresh(project(), true);
        toast('已合并为模块检查单，原零散注意事项已归档。');
      });
    const select = form.elements.moduleDomain, box = $('compactPreviewBox'), submit = $('confirmAction');
    const current = guardUI();
    async function loadPreview() {
      const moduleDomain = select.value, id = ++request;
      const live = () => current() && boundToProject(form) && id === request && select.value === moduleDomain;
      preview = null;
      delete form.dataset.rid;
      delete form.dataset.unsaved;
      submit.disabled = true;
      $('panelError').textContent = '';
      box.textContent = '正在读取合并预览…';
      try {
        const res = await post({ action: 'compactModuleChecklists', projectId: project(), moduleDomain, dryRun: true });
        if (!live()) return;
        if (!res.dryRun || res.moduleDomain !== moduleDomain || res.sourceCount < 2 ||
            res.sourceIds?.length !== res.sourceCount || res.sourceCodes?.length !== res.sourceCount ||
            !res.sourceIds.every((key) => Number.isInteger(res.expectedRevs?.[key])))
          throw Error('合并预览已变化，请重新打开并核对来源与版本。');
        const merged = res.mergedCard;
        box.innerHTML = note(`将合并 ${res.sourceCount} 条注意事项（${res.sourceCodes.join('、')}）并自动归档原碎卡`, true) +
          `<h3>${h(merged.title)}</h3><div class="cardline">${merged.state ? statusCard(merged) : ''}
            ${(merged.tags || []).map((t) => tag(t, 'info')).join('')}</div>
            <pre class="word" tabindex="0">${h(merged.body)}</pre>`;
        preview = res;
        submit.disabled = false;
      } catch (e) {
        if (live()) box.innerHTML = note(e.message, true);
      }
    }
    select.onchange = loadPreview;
    return loadPreview();
  }
  function registryButton() {
    const count = registryEntries('pdk').length + registryEntries('ref').length;
    return `<button type="button" id="openPdkRegistryBtn" class="secondary" data-do="openPdkRegistry"
      aria-expanded="${pdkRegistryOpen}">🧬 工艺库与参考设计库 (${count})</button>`;
  }
  function filterByPdk(cards) {
    const codes = new Map(registryEntries('pdk').map((p) => [pdkTagKey('PDK:' + p.code), 'PDK:' + p.code]));
    const current = state.projectProfile?.targetPdk?.code;
    const currentKey = current && pdkTagKey('PDK:' + current);
    if (currentKey) codes.set(currentKey, 'PDK:' + current);
    if (memPdkFilter === 'current') memPdkFilter = currentKey || '';
    for (const c of state.cards) for (const t of c.tags || []) if (isPdkTag(t)) {
      const key = pdkTagKey(t);
      if (!codes.has(key)) codes.set(key, t);
    }
    let strip = $('memPdkFilters');
    if (!codes.size) {
      strip?.remove();
      memPdkFilter = '';
      return cards;
    }
    const choices = new Map([['', '全部']]);
    for (const [key, label] of codes) {
      if (currentKey && key === currentKey) choices.set(key, 'PDK:' + current + '（当前）');
      else if (key !== 'PDK:通用') choices.set(key, label);
    }
    if (!choices.has('PDK:通用')) choices.set('PDK:通用', '通用 (PDK:通用)');
    choices.set('untagged', '未标工艺');
    if (!choices.has(memPdkFilter)) memPdkFilter = '';
    if (!strip) {
      $('memCatFilters').insertAdjacentHTML('beforebegin',
        '<div class="filters" id="memPdkFilters" data-filter-label="工艺" role="group" aria-label="适用工艺"></div>');
      strip = $('memPdkFilters');
    }
    const counts = new Map([['', 0]]);
    const shown = cards.filter((c) => {
      const tags = new Set((c.tags || []).filter(isPdkTag).map(pdkTagKey));
      if (!tags.size) tags.add('untagged');
      if (matchesStatus(c, filter)) {
        counts.set('', counts.get('') + 1);
        for (const t of tags) counts.set(t, (counts.get(t) || 0) + 1);
      }
      return !memPdkFilter || tags.has(memPdkFilter);
    });
    strip.innerHTML = [...choices].map(([key, label]) =>
      filterChip('memPdkFilter', label, counts.get(key) || 0, key, memPdkFilter)).join('');
    return shown;
  }
  function memoryPage() {
    const tabs = pmic ? libraryTabs() + (pdkRegistryOpen ? pdkRegistryPanel() : '') : '';
    if (pmic && inArchive()) {
      const folder = registryButton() + btn('openExternalLibrary', '📁 导入知识库 / 技能文件夹', 'memory', 'secondary');
      return heading('知识库', '结项时封存的架构与知识仅供查阅。提取到当前项目或本人库时，需重新核实适用条件。',
        folder + skillLibraryButton() + (project() ? '' : btn('project', '＋ 新建知识项目', '', 'primary'))) + tabs + archivePage();
    }
    const more = pmic ? `<details class="pmic-more-menu"><summary class="secondary">更多操作 ▾</summary>
      <div class="pmic-more-pop">${btn('openExternalLibrary', '📁 导入知识库 / 技能文件夹', 'memory', 'ghost')}
        ${btn('nav', '📐 前往目标与规格', 'specs', 'ghost')}${btn('previous', '从已有成果摘取经验', '', 'ghost')}</div></details>` : '';
    const coreFilters = '<div class="filters" id="libraryFilters" role="group" aria-label="知识归属"></div>';
    return (
      heading(
        '知识库',
        pmic ? '项目经验与本人知识可互相转化为待核草稿。本人知识仅存本机，可跨项目检索。'
          : '随时记录。只有核对过的内容才作为现行依据。',
        (pmic ? registryButton() : '') + skillLibraryButton() + btn('knowledge', pmic ? '依据与变更影响' : '分层与设计演进', pmic ? 'evolution' : '', 'secondary') +
          (pmic ? '' : btn('importDocCards', '📄 从文档导入待核指标', '', 'secondary') + btn('previous', '从已有成果摘取', '', 'ghost')) +
          btn('newPersonalCard', '＋ 新建本人知识', '', 'secondary') +
          btn('newCard', pmic ? '＋ 新建项目经验' : '＋ 新建项目知识', '', 'primary') + more,
      ) +
      tabs + (!pmic || libraryFilter === 'project' ? proposalPanel('memory') : '') +
      (pmic ? `<section class="panel specs-deck-panel" id="memDeckPanel">
        ${libraryFilter === 'project' ? `<div class="filters" id="memRoleFilters" data-filter-label="定位" role="group" aria-label="知识定位"></div>
          <div class="filters" id="memModuleFilters" data-filter-label="模块" role="group" aria-label="功能模块"></div>` : ''}
        <div class="filters" id="memCatFilters" data-filter-label="类型" role="group" aria-label="经验类型"></div>
        <div class="tools-row"><input id="lookup" type="search" aria-label="检索知识" maxlength="200" placeholder="检索标题、内容、标签、来源或编号" value="${h(search)}"></div>
        <div class="row spec-toolbar">
          <div class="filters" id="filters" data-filter-label="状态" role="group" aria-label="卡片状态"></div>
          <div class="hgroup spec-toolbar-actions"><span id="memBatchTrigger"></span>
            ${libraryFilter === 'project' ? '<span id="memCompactTrigger"></span>' : ''}
            ${btn('toggleAllMem', memToggleLabel(), '', 'mini secondary', 'id="memToggleAll" aria-controls="tiles"')}</div>
        </div>
        <div id="memBatchBar"></div>
        <div class="cv-list" id="tiles"></div>
      </section>` :
      `<div class="grid"><div class="stack"><section class="panel">${coreFilters}<div class="tools-row"><input id="lookup" type="search" placeholder="检索标题、内容、标签、来源或编号" value="${h(search)}"><select id="kindSel" aria-label="知识类型">${option('', '所有类型', kind)}${Object.entries(
        kinds,
      )
        .map(([k, l]) => option(k, l, kind))
        .join(
          '',
        )}</select></div><div class="filters" id="filters"></div><div class="cv-list" id="tiles"></div></section></div><div class="stack">${goalPanel()}${attention()}<section class="panel"><h2>可复用的经验</h2><p class="subtext">写明依据、成立条件和失效边界。把反例引用到它要挑战的卡片上，选中结论时一起提示。</p></section></div></div>`)
    );
  }
  let timerSearch;
  async function listCards(retried = false) {
    const target = $('tiles');
    if (!target) return;
    const q = search.trim().toLowerCase();
    const reqId = ++cardSearchReq, epoch = projectEpoch, snapVersion = state.version;
    let ids;
    if (q) {
      const current = () => !stopped && reqId === cardSearchReq && epoch === projectEpoch &&
        target === $('tiles') && q === search.trim().toLowerCase();
      const data = await get('search', { q }).catch((e) => { if (current()) searchError(e); });
      if (!current()) return;
      if (!data || (data.version !== undefined && data.version !== state.version)) {
        if (data?.version > state.version) await refresh(project(), true, true);
        else if (data && !retried && state.version !== snapVersion) return listCards(true);
        if (current()) restoreBatchTools('memory:' + libraryFilter);
        return;
      }
      ids = new Set(data.ids);
    }
    let candidates = state.cards.filter((c) => (!pmic || isKnowledgeBaseCard(c)) &&
      (!ids || ids.has(c.id)) && (pmic || !kind || c.kind === kind));
    if (!pmic) {
      const relevant = candidates.filter((c) => matchesStatus(c, filter));
      const counts = { all: relevant.length, project: 0, personal: 0 };
      for (const c of relevant) counts[cardLibrary(c)]++;
      const libraryLabels = { all: '全部', project: '项目知识 · 项目共用', personal: '本人知识 · 跨项目通用' };
      $('libraryFilters').innerHTML = Object.entries(libraryLabels)
        .map(([k, label]) => btn('libFilter', label + ' ' + counts[k], k, k === libraryFilter ? 'sel' : '',
          'aria-pressed="' + (k === libraryFilter) + '"')).join('');
    }
    if (libraryFilter !== 'all') candidates = candidates.filter((c) => cardLibrary(c) === libraryFilter);
    if (pmic) {
      candidates = filterByPdk(candidates);
      if (libraryFilter === 'project') {
        candidates = filterProjectKnowledge(candidates);
        $('memCompactTrigger').innerHTML = moduleChecklistGroups().length
          ? btn('openCompactChecklists', '🧹 合并同模块注意事项', '', 'mini secondary', 'id="compactChecklistsBtn"') : '';
      }
      const relevant = candidates.filter((c) => matchesStatus(c, filter));
      $('memCatFilters').innerHTML = Object.entries({ '': '全部', ...knowledgeKinds }).map(([k, label]) => {
        const count = k ? relevant.filter((c) => c.kind === k).length : relevant.length;
        return filterChip('memKindFilter', label, count, k, kind);
      }).join('');
      if (kind) candidates = candidates.filter((c) => c.kind === kind);
    }
    $('filters').innerHTML = statusFilters(candidates, filter, 'filter');
    const shown = candidates.filter((c) => matchesStatus(c, filter));
    if (pmic) {
      filteredBatchIds.set('memory:' + libraryFilter, new Set(shown.map((c) => c.id)));
      $('memToggleAll').textContent = memToggleLabel();
      $('memToggleAll').disabled = !shown.length;
    }
    target.innerHTML =
      (pmic && shown.length ? deckColumns(shown.slice(0, limit), memTile) : shown.slice(0, limit).map(tile).join('')) ||
      empty('没有符合条件的卡片', '调整筛选，或从工作现场留下一条想法。');
    if (pmic) {
      target.dataset.filteredCount = shown.length;
      pendingBatchSearch.delete('memory:' + libraryFilter);
      renderBatchTools('memory:' + libraryFilter);
    }
    if (shown.length > limit) target.insertAdjacentHTML('beforeend', btn('more', '再显示 32 条'));
  }
  function references(c) {
    const refs = effectiveCardRefs(c);
    return state.cards
      .filter((x) => x.state === 'active' && !x.stale && x.id !== c?.id)
      .map((x) => {
        const old = pmic && c?.stale && refs.find((r) => r.id === x.id && r.rev !== x.rev);
        const checked = (pmic || !c?.stale) && refs.some((r) => r.id === x.id && r.rev === x.rev) ? 'checked' : '';
        return `<label class="check"><input type="checkbox" name="ref" value="${h(x.id)}" data-library="${h(cardLibrary(x))}" data-rev="${h(x.rev)}" ${checked}><span><span class="mono">${h(x.code)} · R${h(x.rev)}</span>　${h(short(x.title, 83))}${old ? `<small class="amber">（原引 R${h(old.rev)} 已更新，请复核后勾选）</small>` : ''}</span></label>`;
      })
      .join('');
  }
  function libraryChoices(c, fixed = false) {
    if (c.id) return '<div class="cardline">' + libraryBadge(c) + '</div>';
    const options = { project: '适用于当前项目 · 待核草稿仅存本机',
      personal: '跨项目通用经验与规范 · 仅存本机，在本机查重' };
    return `<fieldset class="team-domains knowledge-libraries"><legend>知识归属</legend>
      <div class="cols">${Object.entries(options).map(([key, text]) =>
        `<label class="check"><input type="radio" name="library" value="${key}" ${cardLibrary(c) === key ? 'checked' : fixed ? 'disabled' : ''}>
        <span><b>${pmic && key === 'project' ? '本项目沉淀经验' : libraries[key]}</b><small>${text}</small></span></label>`).join('')}</div></fieldset>`;
  }
  function cardFields(fd, spec) {
    const kind = fd.get('kind');
    let tags = [...new Set(listText(fd.get('tags')))];
    if (spec) {
      if (tags.filter((t) => t !== '规格基线').length > 23)
        throw Error('规格与边界条目最多填写 23 个自定义标签（系统自动保留「规格基线」标记）。');
      tags = baselineTags(tags);
    } else if (pmic && ['rule', 'note'].includes(kind)) tags = reusableTags(tags);
    if (pmic && !spec && fd.get('pdkTag')) {
      const selected = fd.get('pdkTag');
      if (!tags.includes(selected)) tags.push(selected);
      if (tags.length > 24) throw Error('含工艺标签在内，知识卡最多填写 24 个标签。');
    }
    return { kind, title: fd.get('title'), body: fd.get('body'), scope: fd.get('scope'), source: fd.get('source'), tags };
  }
  function auditMarkup(a, library, allowMerge, editorKinds, spec) {
    const m = a.combined, offline = library === 'personal' || a.source === 'template';
    const suggestedLabel = editorKinds[a.suggestedKind] || kindLabel({ kind: a.suggestedKind });
    const meta = [spec ? '本项目规格与边界' : libraries[a.suggestedLibrary], suggestedLabel, ...(a.suggestedTags || [])].filter(Boolean);
    const reason = spec && a.suggestedLibrary === 'personal' ? '' : a.libraryReason;
    const engine = offline ? '本机工程规则' : a.engine || 'AI';
    const suggestions = `<div class="audit-meta"><div class="row"><b>分类建议</b><small>${h(engine)}</small></div>
      <div>${h(meta.join(' · '))}</div>${reason ? '<small>' + h(reason) + '</small>' : ''}</div>
      ${btn('applyAuditMeta', offline ? '采用本机分类与标签建议' : '采用 AI 分类与标签建议', '', 'mini secondary')}`;
    let result;
    if (a.verdict === 'clean') {
      result = `<div class="audit-result pass">查重通过，未发现与现有${libraries[library]}冲突，可安全入库</div>`;
    } else if (a.verdict === 'merge' && m) {
      const target = m.targetCode + ' · R' + m.targetRev;
      result = `<div class="audit-result"><b>发现同主题${libraries[library]} · ${h(target)}</b><p>${h(m.summary)}</p>
        <div class="audit-preview"><b>融合预览 · ${h(m.title)}</b><p class="wrap">${h(m.body)}</p>
          <p class="wrap">适用范围 · ${h(m.scope || '待补充')}</p><small>${h(m.tags.join(' · '))}</small></div>
        ${allowMerge ? btn('applyAuditMerge', '采用融合方案并结合至 ' + m.targetCode, '', 'mini primary') : ''}</div>`;
    } else if (a.verdict === 'conflict' || a.verdict === 'needs_detail') {
      result = `<div class="audit-result needs-detail"><b>${verdictLabels[a.verdict]} · 请补充后重新核验</b>
        ${auditQuestions(a)}${btn('focusAuditScope', '补充适用条件与例外', '', 'mini')}</div>`;
    } else throw Error('查重结果不完整，请重新核验。');
    return `<div class="stack compact">${suggestions}${result}</div>`;
  }
  function cardCommand(c, fd, refs, mergeTarget, spec, original) {
    const active = fd.has('active'), reason = fd.get('reason').trim();
    const personal = (fd.get('library') || cardLibrary(c)) === 'personal';
    const target = mergeTarget || (c.id ? c : null), head = target && card(target.id);
    // Read actual checkbox choices before restoring untouched automatic pins.
    const explicitRefIds = pmic && (head?.origin === 'worker' || Array.isArray(head?.autoRefs))
      ? refs.filter((r) => head.decoupledRefs?.some((a) => a.id === r.id && a.rev === r.rev)).map((r) => r.id)
      : [];
    if (target && (!head || head.rev !== target.rev || head.state === 'retired' ||
        cardLibrary(head) !== (personal ? 'personal' : 'project') || (mergeTarget && head.stale) ||
        (c.id && !!head.shared !== !!c.shared)))
      throw Error('知识卡版本或归属已变化，请重新核对最新版。');
    if (pmic && head) {
      if (JSON.stringify(effectiveCardRefs(head)) !== JSON.stringify(effectiveCardRefs(target)))
        throw Error('关联依据已变化，请重新打开知识卡核对。');
      // Only the visible checklist is rebound. Keep unrelated worker inputs as provenance
      // unless removed explicitly, replaced by a newer revision or undergoing revalidation.
      if (!head.stale && head.decoupledRefs?.length && !fd.has('dropDecoupled'))
        refs = [...refs, ...head.decoupledRefs.filter((r) => !refs.some((selected) => selected.id === r.id))];
    }
    const fields = { ...cardFields(fd, spec), refs, pinned: fd.has('pinned') };
    const shared = Boolean(mergeTarget ? head?.shared : (head?.shared || c.shared));
    const teamProject = !personal && state.collab?.enabled;
    const proposing = teamProject && !canApproveKnowledge() && (active || shared || mergeTarget);
    const publish = teamProject && (shared || (active && fd.has('shared')));
    if ((proposing || publish) && refs.some((ref) => cardLibrary(card(ref.id)) === 'personal'))
      throw Error('本人知识仅存本机。请先将引用的本人知识转入项目知识，或取消该引用。');
    if (proposing) {
      if (!canProposeKnowledge()) throw Error('请先认领职责域，再提报项目知识。');
      if (refs.some((ref) => !card(ref.id)?.shared) || (mergeTarget && !head.shared))
        throw Error('项目提案只能引用或融合已共享的项目知识。请先联系负责人共享上游依据。');
      const op = mergeTarget ? 'merge' : shared ? 'revise' : 'create';
      return { action: 'proposeCard', op, ...(op === 'create' ? {} : { targetId: target.id, baseRev: target.rev }),
        ...(op !== 'create' && explicitRefIds.length ? { explicitRefIds } : {}),
        ...(pmic && original ? {convertFrom: {id: original.id, rev: original.rev}} : {}),
        card: fields, reason };
    }
    if (head && !cardWritable(head)) throw Error('知识归属或职责席位已变化，请重新核对。');
    const data = { action: target ? 'revise' : 'capture', ...fields, reason, state: active ? 'active' : 'draft' };
    if (explicitRefIds.length) data.explicitRefIds = explicitRefIds;
    if (target) Object.assign(data, { id: target.id, rev: target.rev });
    if (spec) data.library = 'project';
    else if (personal) data.library = 'personal';
    if (pmic && data.state === 'active' && data.library !== 'personal' &&
        ['capture', 'revise', 'activate'].includes(data.action)) {
      if (fd.has('confirmConflict')) {
        if (!reason) throw Error('确认并存生效须在理由栏写明通道、子模块或适用前提差异。');
        data.confirmConflict = true;
      } else data.checkProjectConflict = true;
    }
    if (publish) {
      if (!shared) data.shared = true;
      if (refs.some((ref) => !card(ref.id)?.shared)) data.autoShareRefs = true;
    }
    return conversionFields(original, data);
  }
  const pendingChange = '已提交变更，等待主机在线确认后同步生效。';
  async function saveCard(data, rid, revealConflict) {
    const current = guardUI();
    try {
      return await mutation(data, rid);
    } catch (e) {
      if (current() && e.status === 400 && /^与现行\s+[KM]\d+\s+冲突/.test(e.message)) revealConflict();
      // Legacy core stores resolve the library by ID. PMIC validates it on every personal revision.
      if (pmic || !current() || data.action !== 'revise' || data.library !== 'personal' ||
          cardLibrary(card(data.id)) !== 'personal' || card(data.id)?.rev !== data.rev ||
          e.status !== 400 || e.message !== '操作包含未授权或不支持的字段。') throw e;
      const { library, ...revision } = data;
      return mutation(revision, rid);
    }
  }
  function specEditor(c = {}, hint = {}, fromNote = false) {
    return cardEditor(c, { ...hint, spec: true }, fromNote);
  }
  function conversionIsLocal(original) {
    if (!pmic || !original) return false;
    const latest = card(original.id);
    return isLocalOnlyCard(original) || (latest && isLocalOnlyCard(latest));
  }
  function conversionTags(original, tags, opening = false) {
    if (!conversionIsLocal(original) || tags.includes('NDA:仅本机')) return tags;
    const copy = [...tags];
    // Match the server's direct-copy rule when the source already has 24 tags.
    // After opening, reject over-budget edits rather than removing a user's additions.
    if (opening && copy.length === 24) {
      const drop = copy.findLastIndex(t => !isPdkTag(t) && !/^模块[:：]/.test(t) &&
        !['参考设计清单', '器件选型表'].includes(t));
      copy.splice(drop, 1);
    }
    return [...copy, 'NDA:仅本机'];
  }
  function conversionFields(original, data) {
    if (!pmic || !original) return data;
    const tags = conversionTags(original, data.tags);
    if (tags.length > 24) throw Error('含保密标记和工艺标签在内，知识卡最多填写 24 个标签。');
    return { ...data, tags, convertFrom: { id: original.id, rev: original.rev } };
  }
  async function copyDraft(original, copy, kind, form) {
    const rid = (form.dataset.convertRid ||= uid());
    if (!pmic || original.kind === kind)
      return mutation({ action: 'convertKnowledgeCard', cardId: original.id, sourceRev: original.rev,
        targetLibrary: copy.library }, rid);

    // Legacy personal cards whose kind is no longer allowed in PMIC knowledge remap kind on promotion.
    const current = guardUI();
    const latest = (await get('history', { id: original.id })).history.at(-1);
    if (!current() || !boundToProject(form)) throw Error(projectHint);
    if (latest?.id !== original.id || latest.rev !== original.rev || latest.state !== original.state ||
        !!latest.stale !== !!original.stale)
      throw Error('原卡已变化，请重新打开最新版再转化。');
    const { library, title, body, scope, source, tags } = copy;
    const data = { action: 'capture', library, kind, title, body, scope, source, tags, state: 'draft', shared: false, refs: [] };
    if ((original.origin === 'worker' && original.state === 'draft') || original.unverifiedWorkerDraft) data.origin = 'worker';
    return mutation(conversionFields(original, data), rid);
  }
  function showSavedLibrary(library) {
    if (!pmic || page !== 'memory' || libraryFilter === library) return;
    resetMemoryFilters();
    libraryFilter = library;
  }
  function cardEditor(c = {}, hint = {}, fromNote = false) {
    const prefill = pmic && hint.prefillMerge;
    const draft = prefill && hint.sourceDraft;
    let mergeReason = '';
    if (prefill) {
      c = { ...c, title: prefill.title, body: prefill.body, scope: prefill.scope, tags: conversionTags(draft, prefill.tags) };
      mergeReason = (prefill.summary || '融合待核卡') + '（源自待核 ' + draft.code + '）';
    }
    const id = c.id,
      original = hint.original,
      linked = references(c),
      current = !prefill && c.state === 'active' && !c.stale,
      recheck = c.stale && c.origin === 'worker',
      approver = canApproveKnowledge(), proposingEdit = c.shared && !approver;
    const spec = pmic && !!hint.spec;
    const reviewExtraction = pmic && !!hint.reviewExtraction;
    const editorKinds = !pmic ? kinds : !spec ? knowledgeKinds :
      id && c.kind === 'note' ? { ...specEditorKinds, note: specKinds.note } : specEditorKinds;
    const initialKind = c.kind || hint.kind;
    const selectedKind = Object.hasOwn(editorKinds, initialKind) ? initialKind : spec ? 'rule' : 'note';
    let mergeTarget = prefill ? c : null, preMergeSnapshot = null, audit = null, checking = false, needsReview = '', auditVersion = 0;
    const mergeSource = () => draft || (mergeTarget && id && mergeTarget.id !== id ? c : null);
    const activeSource = () => original || mergeSource();
    const warning = c.stale
      ? note(c.staleReasons.join(' / ') + ' 请重新核对依据并填写理由。保存后保留原卡号，形成经人工复核的新修订。勾选核实后生效，否则待核。', true)
      : '';
    const conversion = original && (c.library === 'personal'
      ? `吸收后保留原项目卡 ${original.code}。请去除特定项目保密代号并核对跨项目通用条件；可直接存为本人待核草稿，或查重后与既有本人经验融合升版。`
      : `转入后保留 ${original.code} 本人知识原卡。请核对项目适用条件，查重前请去除私人信息。`);
    const ownership = spec ? '<div class="cardline">' + tag('本项目规格与边界', 'info') + '</div>' : libraryChoices(c, !!original || reviewExtraction);
    const tags = conversionTags(original || draft, c.tags || hint.tags || []);
    const existingPdk = pmic && !spec && tags.find(isPdkTag);
    const targetCode = pmic && !spec && !id && !original && !existingPdk && state.projectProfile?.targetPdk?.code;
    const defaultPdk = targetCode ? 'PDK:' + targetCode : '';
    const tagInput = field('标签，以逗号分隔', 'tags', otherTags(tags, existingPdk).join('，'), 840, '例如 电源，启动，量测');
    const mergeNote = prefill ? note(`融合预览 · ${draft.code} → ${c.code}。核对内容与依据后保存升版，源卡不会自动撤回。保存后可撤回 ${draft.code}。`) : '';
    const privacy = conversionIsLocal(original || draft) ? note('原卡或其依据仅限本机，转化后保留「NDA:仅本机」标记，不能共享或融合至现行卡。', true) : '';
    const retained = pmic && !c.stale && c.decoupledRefs?.length
      ? check('dropDecoupled', '移除原交付保留的跨模块引用（不参与当前复查） ' +
        c.decoupledRefs.map((r) => (card(r.id)?.code || '原卡') + ' · R' + r.rev).join('、')) : '';
    const body = `${mergeNote}${conversion ? note(conversion) : ''}${privacy}${hint.warning ? note(hint.warning, true) : ''}${ownership}
 ${warning}${pmic && (id || original) && initialKind !== selectedKind ? note('原类型不再用于工程知识库。保存前请确认新的知识类型。', true) : ''}
 <div class="cols"><label class="form-group"><span>类型</span><select name="kind">${Object.entries(editorKinds)
      .map(([k, n]) => option(k, n, selectedKind)).join('')}</select></label>
 ${field(spec ? '条目名称 / 参数名' : '标题', 'title', c.title || hint.title || '', 160,
   spec ? '例如 SW 节点瞬态耐压红线 / 反馈基准电压精度 VFB' : '留空时用正文首行')}</div>
 ${field(spec ? '硬边界规则或定量规格明细' : '正文 · 保留原话与数值', 'body', c.body || '', 32000,
   spec ? '写明 Min / Typ / Max 数值、单位及不可越过的约束条件' : '这条信息改变了哪个判断？', 5, true)}
 ${field(spec ? '测试工况与适用范围' : '适用条件与例外', 'scope', c.scope || hint.scope || '', 2000,
   spec ? '例如 VIN = 2.25~5.5V, TJ = -40~125°C, PWM 模式' : '适用版本、工况、不可外推的范围', 2)}
 ${field(spec ? '规格书页码与来源定位' : '依据与定位', 'source', c.source || '', 2000,
   spec ? '例如 TI-TPS628303.pdf · [p.4] / 立项需求书表 2' : '文件版次、页码、工单、证据编号', 2)}
 ${pmic && !spec ? `<div class="cols">${tagInput}${pdkTagSelector()}</div>` : tagInput}
 <section class="card-audit">
   ${btn('auditCard', 'AI 分析分类与查重校验', '', 'secondary', 'id="auditCardBtn" aria-controls="cardAuditBox"')}
   <div id="cardAuditBox" role="status" aria-atomic="true"></div>
   ${pmic ? `<div id="cardConflictOverride" hidden>${check('confirmConflict', '我已核对两卡分属不同电源轨/通道或适用前提，确认并存生效')}</div>` : ''}
   <div id="cardMerge" hidden></div>
 </section>
 <details ${c.stale ? 'open' : ''}><summary>关联依据 · ${spec ? '勾选现行依据或填写规格书页码与来源定位' : recheck ? '勾选现行依据卡，或在“依据与定位”写明核实后的外部依据' : '反例请勾选它要核对的结论'}</summary><div class="sourceList">${linked || '<p class="muted">还没有可引用的现行卡。</p>'}${retained}</div></details>
 ${field(id ? '本次修订或采纳的理由' : '判断理由（可选）', 'reason', mergeReason, 1000, '说明为什么这样选，哪种情况需要推翻', 2, !!id)}
          ${check('pinned', spec ? '作为常驻依据。规格指标与硬边界规则生效后始终随附。' : pmic
    ? '固定此卡。项目经验核实后随附，固定本人知识不会自动授权外发。' : '作为常驻依据。工作规范生效后始终随附。', c.pinned)}
 ${original ? '<div id="conversionHint">' + note('转化首次保存统一存为待核草稿且不自动共享；保存后可在目标库核对条件后再启用或共享，也可先查重结合至既有现行卡') + '</div>' : ''}
 ${check('active', '我已核实这条内容，允许后续工作在适用范围内引用。', current)}
 <div id="cardShare"></div>
 <p class="notice-text">未勾选核实将保存为待核。改版会让依赖旧版的判断和工作进入复查。${c.origin === 'worker' ? '原交付来源始终保留。' : ''}</p>`;
    const newTitle = !pmic ? '新建知识卡' : spec ? '新增规格或硬边界' :
      cardLibrary(c) === 'project' ? '新建项目经验' : '新建本人知识';
    const saveLabel = id ? '保存修订' : pmic ? '保存条目' : '保存知识卡';
    const f = modal(
      id ? c.code + (proposingEdit ? ' · 提议修订' : c.stale ? ' · 重验修订' : ' · 修订或采纳') :
        original ? (c.library === 'personal' ? '吸收到本人知识' : '转入项目知识') : newTitle,
      body,
      saveLabel,
      async (fd, form, submitter) => {
        if (checking) throw Error('正在分析，请等查重结束后再提交。');
        if (prefill && currentBatchItem(card(draft.id))?.combined !== prefill)
          throw Error('待核卡或权限已变化，请重新验核。');
        if (library() === 'project' && projectReadOnly()) throw Error(readOnlyHint);
        // Disabled radio buttons are omitted from FormData, including the locked merge library.
        fd.set('library', library());
        if (reviewExtraction) {
          fd.set('library', 'project');
          fd.delete('active');
          fd.delete('shared');
        }
        if (original && (!mergeTarget || pmic)) {
          const head = card(original.id);
          if (!head || head.rev !== original.rev || head.state === 'retired' || cardLibrary(head) === c.library)
            throw Error('原卡已变化，请重新打开最新版再转化。');
          if (mergeTarget && conversionIsLocal(original)) throw Error('原卡仅限本机，请撤销融合并存为待核草稿。');
        }
        const ms = pmic && mergeSource();
        if (ms) {
          const msHead = card(ms.id);
          if (!msHead || msHead.rev !== ms.rev || msHead.state === 'retired')
            throw Error('待核卡或拟融合的现行卡已变化，请重新查重。');
          if (conversionIsLocal(ms) &&
              (mergeTarget?.shared || (!approver && state.collab?.enabled && library() === 'project')))
            throw Error('待核卡含仅限本机保密资料，不能融合至共享知识或发起协同提案。');
        }
        if (original && !mergeTarget) {
          fd.delete('active');
          fd.delete('shared');
        }
        if (original && !mergeTarget && (!form.dataset.unsaved || submitter?.id === 'convertKnowledgeCard')) {
          if (form.dataset.unsaved && !confirm('一键转化只复制原卡，本次编辑不会保留。仍要存为待核草稿吗？')) return;
          const result = await copyDraft(original, c, selectedKind, form);
          if (!boundToProject(form)) return;
          if (!result?.pending) showSavedLibrary(c.library);
          close();
          await refresh(project(), true);
          if (pmic && result?.pending) toast(pendingChange);
          else toast(`${result.code} 已存为${libraries[c.library]}待核草稿，原卡 ${original.code} 已保留。`);
          return;
        }
        if (library() === 'project' && approver !== canApproveKnowledge())
          throw Error('职责席位已变化，请重新打开知识卡核对权限。');
        if (mergeTarget && !fd.has('active')) throw Error('请核实融合后的内容并勾选生效，再提交升版。');
        if (mergeTarget && !fd.get('reason').trim()) throw Error('请填写融合升版理由。');
        const refs = [...form.querySelectorAll('input[name=ref]:checked:enabled')].map((v) => ({
          id: v.value,
          rev: Number(v.dataset.rev),
        }));
        if (recheck && !fd.get('reason').trim()) throw new Error('请填写修订原因。');
        if (recheck && !refs.length && !fd.get('source').trim())
          throw new Error('重验修订须勾选现行依据卡，或写明核实后的外部依据与定位。');
        const data = cardCommand(c, fd, refs, mergeTarget, spec, activeSource());
        if (reviewExtraction && data.action === 'capture') Object.assign(data, { origin: 'worker', library: 'project' });
        if (original?.origin === 'worker' && original.state === 'draft' && data.action === 'capture')
          data.origin = 'worker';
        if (pmic && data.action === 'capture' && data.origin === 'worker' && refs.length)
          data.explicitRefIds = refs.map((r) => r.id);
        if ((data.state === 'active' || data.action === 'proposeCard') && needsReview &&
            !(needsReview === 'conflict' && data.confirmConflict))
          throw Error('请先补充适用条件与例外，再重新核验。');
        const result = await saveCard(data, (form.dataset.rid ||= uid()), revealConflict);
        if (!spec && !result?.pending && data.action !== 'proposeCard') showSavedLibrary(library());
        close();
        if (fromNote) {
          draftText = '';
          advice = {};
        }
        await refresh(project(), true);
        if (pmic && result?.pending) toast(pendingChange);
        else if (data.action === 'proposeCard') toast(proposalResult(result));
        else if (mergeTarget) toast('已结合至 ' + mergeTarget.code + '，原版本可追溯。');
        else if (original && result.code)
          toast(`${result.code} 已存为${libraries[c.library]}${data.state === 'draft' ? '待核草稿' : ''}。`);
        else toast('已保存，版本记录可追溯。');
      },
    );
    const fields = f.elements, box = $('cardAuditBox'), trigger = $('auditCardBtn'), mergeBox = $('cardMerge');
    const library = () => spec ? 'project' : fields.library?.value || cardLibrary(c);
    let useProjectPdk = !!defaultPdk;
    if (fields.pdkTag) populatePdkTags(fields.pdkTag, existingPdk || '', defaultPdk);
    const override = $('cardConflictOverride');
    function revealConflict() {
      if (!override || library() !== 'project' || fields.active.disabled || !approver) return;
      if (override.hidden) fields.confirmConflict.checked = false;
      override.hidden = false;
      override.scrollIntoView({ block: 'nearest' });
    }
    function hideConflict() {
      if (!override) return;
      override.hidden = true;
      fields.confirmConflict.checked = false;
    }
    const mayMerge = (target) => {
      if (reviewExtraction || conversionIsLocal(original)) return false;
      if (pmic && id && conversionIsLocal(c) && (target?.shared || (!canApproveKnowledge() && state.collab?.enabled && library() === 'project')))
        return false;
      if (pmic && (!target || spec !== isSpecBaselineCard(target) || !Object.hasOwn(editorKinds, target.kind))) return false;
      return library() === 'personal' || canApproveKnowledge() || (target?.shared && canProposeKnowledge());
    };
    const share = $('cardShare'), submit = $('confirmAction');
    function syncShare() {
      if (!fields.shared) return;
      const localTags = pmic && localPdkTags();
      const local = pmic && (conversionIsLocal(activeSource()) ||
        fields.pdkTag?.selectedOptions[0]?.dataset.localOnly === '1' ||
        tags.includes('NDA:仅本机') || listText(fields.tags.value).some((t) =>
          t === 'NDA:仅本机' || (isPdkTag(t) && localTags.has(pdkTagKey(t)))));
      fields.shared.disabled = fields.active.disabled || !canApproveKnowledge() || local;
      if (local) fields.shared.checked = false;
    }
    // Keep the normal save first in DOM order so Enter always submits the edited fields.
    if (original) submit.insertAdjacentHTML('afterend',
      '<button type="submit" class="secondary" id="convertKnowledgeCard" formnovalidate title="直接复制原卡，保留原卡版本">一键直接存为待核草稿</button>');
    function updateLibrary() {
      hideConflict();
      const personal = library() === 'personal';
      if (useProjectPdk) fields.pdkTag.value = personal ? '' : defaultPdk;
      const draftOnly = reviewExtraction || (!!original && !mergeTarget);
      for (const radio of f.querySelectorAll('[name=library]')) {
        radio.disabled = !!mergeTarget || ((!!original || reviewExtraction) && !radio.checked) ||
          (radio.value === 'project' && projectReadOnly());
      }
      fields.active.disabled = draftOnly;
      if (draftOnly) fields.active.checked = false;
      if (original) {
        $('conversionHint').hidden = !draftOnly;
        $('convertKnowledgeCard').hidden = !draftOnly;
        $('convertKnowledgeCard').disabled = !draftOnly;
      }
      trigger.textContent = personal || conversionIsLocal(activeSource()) ? '本机分析分类与查重校验' : 'AI 分析分类与查重校验';
      const shared = Boolean(mergeTarget ? mergeTarget.shared : c.shared);
      if (!state.collab?.enabled || personal) share.innerHTML = '';
      else if (!canApproveKnowledge()) share.innerHTML = note(canProposeKnowledge()
        ? '项目知识经查重并提交负责人核准后同步全员。未勾选核实时新卡仅存为本机待核。'
        : '当前没有职责席位。可保存本机待核卡，认领职责后再提报。');
      else if (shared) share.innerHTML = note(mergeTarget ? '结合升版后将同步给团队。' : '已共享，修订或撤回会同步给团队。');
      else {
        share.innerHTML = check('shared', '同步给协同团队（核实后生效，未共享的项目依据一并同步）', !draftOnly && !mergeTarget);
        syncShare();
      }
      for (const ref of f.querySelectorAll('[name=ref]')) {
        ref.disabled = (personal && ref.dataset.library !== 'personal') || ref.value === mergeTarget?.id;
        ref.closest('label').hidden = ref.disabled;
      }
      updateLabel();
    }
    function updateLabel() {
      const proposal = library() === 'project' && !canApproveKnowledge() && (fields.active.checked || proposingEdit || mergeTarget);
      submit.textContent = proposal ? '提交项目知识提案' : mergeTarget ? '结合至 ' + mergeTarget.code + ' 并升版' : saveLabel;
    }
    function invalidate() {
      // Editing discards suggestions. Only a fresh clean/merge verdict clears needsReview.
      auditVersion++;
      audit = null;
      if (box.textContent) box.textContent = '内容已变更，请重新查重。';
    }
    f.addEventListener('input', (e) => {
      if (e.target.name === 'pdkTag') useProjectPdk = false;
      if (pmic && ['pdkTag', 'tags'].includes(e.target.name)) syncShare();
      if (e.target.name === 'library') {
        updateLibrary();
      }
      if (override && ['title', 'body', 'scope', 'kind'].includes(e.target.name)) fields.confirmConflict.checked = false;
      if (mergeTarget && ['title', 'body', 'scope', 'source', 'kind'].includes(e.target.name))
        fields.active.checked = false;
      if (e.target.name === 'active') updateLabel();
      if (['library', 'title', 'body', 'scope', 'source', 'tags', 'pdkTag', 'kind'].includes(e.target.name)) invalidate();
    });
    trigger.onclick = async () => {
      if (!boundToProject(f)) return tell(projectHint);
      if (!fields.body.reportValidity() || checking) return;
      const same = guardUI(), version = ++auditVersion, targetId = mergeTarget?.id || id;
      checking = trigger.disabled = true;
      audit = null;
      $('panelError').textContent = '';
      box.textContent = '正在分析分类，核对' + libraries[library()] + '…';
      try {
        const result = await post({ action: 'analyzeKnowledge', projectId: project(),
          ...conversionFields(activeSource(), cardFields(new FormData(f), spec)),
          ...(pmic && library() === 'project' ? { pmicModule: spec ? 'specs' : 'memory' } : {}),
          ...(targetId ? { targetId } : {}), library: library() });
        if (!same() || version !== auditVersion) return;
        box.innerHTML = auditMarkup(result, library(), !targetId && mayMerge(card(result.combined?.targetId)), editorKinds, spec);
        audit = result;
        needsReview = ['needs_detail', 'conflict'].includes(result.verdict) ? result.verdict : '';
        if (needsReview === 'conflict') revealConflict();
        else hideConflict();
        box.scrollIntoView({ block: 'nearest' });
      } catch (e) {
        if (same() && version === auditVersion) box.textContent = e.message || '核验失败，请稍后重试。';
      } finally {
        checking = trigger.disabled = false;
      }
    };
    box.onclick = (ev) => {
      const op = ev.target.closest('button')?.dataset.do;
      if (!audit || !op) return;
      if (op === 'focusAuditScope') {
        fields.scope.focus();
        fields.scope.scrollIntoView({ block: 'center' });
      } else if (op === 'applyAuditMeta') {
        if (Object.hasOwn(editorKinds, audit.suggestedKind) && fields.kind.value !== audit.suggestedKind) {
          fields.kind.value = audit.suggestedKind;
          if (override) fields.confirmConflict.checked = false;
          refreshReasons?.();
          if (mergeTarget) fields.active.checked = false;
        }
        if (audit.suggestedTags) fields.tags.value = (pmic ? otherTags(conversionTags(activeSource(), reusableTags(audit.suggestedTags)),
          fields.pdkTag?.value) : audit.suggestedTags).join('，');
        if (pmic) syncShare();
        if (!spec && fields.library && !original && !reviewExtraction && !mergeTarget && library() !== 'personal' && Object.hasOwn(libraries, audit.suggestedLibrary) &&
            library() !== audit.suggestedLibrary) {
          fields.library.value = audit.suggestedLibrary;
          updateLibrary();
          invalidate();
        } else ev.target.disabled = true;
        f.dataset.unsaved = '1';
      } else if (op === 'applyAuditMerge') {
        const m = audit.combined, target = card(m.targetId);
        if (!target || !mayMerge(target) || target.rev !== m.targetRev || target.code !== m.targetCode ||
            target.state !== 'active' || target.stale || cardLibrary(target) !== library())
          return tell('拟结合的' + libraries[library()] + '已变化，请重新查重。');
        preMergeSnapshot = {
          values: ['title', 'body', 'scope', 'source', 'kind', 'tags', 'reason', ...(fields.pdkTag ? ['pdkTag'] : [])]
            .map((key) => [key, fields[key].value]),
          checked: [...f.querySelectorAll('[name=pinned], [name=ref]')].map((el) => [el, el.checked]),
          active: fields.active.checked,
          shared: fields.shared?.checked,
          unsaved: f.dataset.unsaved,
        };
        mergeTarget = pmic ? target : { id: target.id, code: target.code, rev: target.rev, shared: Boolean(target.shared) };
        fields.reason.required = Boolean(mergeTarget || id);
        fields.reason.labels[0].querySelector('span').textContent = '融合升版理由';
        fields.kind.value = target.kind;
        fields.body.value = m.body;
        fields.scope.value = m.scope;
        fields.source.value ||= target.source || '';
        fields.tags.value = (spec ? m.tags.filter((t) => t !== '规格基线').slice(0, 23) :
          otherTags(m.tags, fields.pdkTag?.value)).join('，');
        fields.title.value = m.title;
        fields.title.dispatchEvent(new Event('input', { bubbles: true }));
        fields.reason.value ||= m.summary || '融合补充知识';
        refreshReasons?.();
        fields.pinned.checked ||= !!target.pinned;
        // PMIC requires fresh engineer verification. Core 1.3 retains its existing merge flow.
        fields.active.checked = !pmic;
        for (const ref of f.querySelectorAll('[name=ref]'))
          if (effectiveCardRefs(target).some((r) => r.id === ref.value && r.rev === Number(ref.dataset.rev))) ref.checked = true;
        box.textContent = '';
        mergeBox.hidden = false;
        mergeBox.textContent = '已采用融合方案 · ' + target.code + ' R' + target.rev + '。请核对正文、依据和适用范围后升版。';
        mergeBox.insertAdjacentHTML('beforeend', btn('undoAuditMerge', '撤销融合方案', '', 'mini secondary', 'id="undoAuditMerge"'));
        $('undoAuditMerge').onclick = () => {
          const snapshot = preMergeSnapshot;
          mergeTarget = preMergeSnapshot = null;
          fields.reason.required = Boolean(mergeTarget || id);
          fields.reason.labels[0].querySelector('span').textContent = fields.reason.required ? '判断理由' : '判断理由（可选）';
          for (const [key, value] of snapshot.values) fields[key].value = value;
          refreshReasons?.();
          for (const [el, checked] of snapshot.checked) el.checked = checked;
          fields.active.checked = !!snapshot.active;
          fields.title.dispatchEvent(new Event('input', { bubbles: true }));
          if (!snapshot.unsaved) delete f.dataset.unsaved;
          mergeBox.hidden = true;
          mergeBox.replaceChildren();
          $('panelError').textContent = '';
          updateLibrary();
          if (fields.shared && !fields.shared.disabled) fields.shared.checked = !!snapshot.shared;
          fields.body.focus();
        };
        updateLibrary();
        fields.body.focus();
      }
    };
    updateLibrary();
    if (reviewExtraction && hint.carriedNote) f.dataset.unsaved = '1';
    // Record the editable values only after the library, references and conversion locks are set.
    const refreshReasons = pmic ? bindReasonPresets(f, 'reason', () => {
      if (!spec) return reasonPresets.knowledge;
      if (fields.kind.value === 'rule') return reasonPresets.rule;
      if (fields.kind.value === 'question') return reasonPresets.question;
      return reasonPresets.target;
    }) : null;
    if (pmic) fields.kind.addEventListener('change', refreshReasons);
    fields.body.focus({ preventScroll: true });
  }
  const canProposeChange = (c) => c?.shared && c.state !== 'retired' && cardLibrary(c) === 'project' && canProposeKnowledge();
  // Keep edited copies (capture) aligned with core_export._private and convertKnowledgeCard.
  function isPrivateProvenanceText(raw) {
    const drive = /[a-z]:\\|(?<![a-z])[a-z]:\/(?![a-z](?=$|[\s,;，。；、)】）\]"'》〉〕」』”’]|\.(?=\s|$)))/i;
    const path = /file:[\\/]|\\\\|(?<![:/])\/\/[^/\s]+\/|[~][\\/]|\.\.[\\/]|(?<![\p{L}\p{N}_])\.[\\/]|\$home[\\/]|%\w+%/iu;
    // A bare chip hierarchy such as /TOP/X1/M0 is valid. Match roots and file-like components.
    const unix = /(?:^|[\s:=("'【《〈（〔「『`‘“\[{<.])\/(?:(?:home|users|root|tmp|private|mnt|var|opt|etc|srv|volumes|usr|bin|sbin|dev|proc|lib(?:32|64)?|media|storage|workspace|applications|scratch)(?:\/|(?=\s|$))|(?:sys|boot|run|data|system|export)\/|(?!\/)(?:[^\s/]+\/)+[^\s/]*\.[a-z][a-z0-9_-]*)/i;
    const embedded = /\/(?:home|users|root|tmp|mnt|var|etc|opt)\//i;
    const secret = /AW12@|\bbearer\s+\S|PRIVATE KEY|(?:https?|ssh|ftp):\/\/[^\s/]+@|(?:AKIA|ASIA)[a-z0-9]{16}|(?:sk-|github_pat_|gh[pousr]_|xox[baprs]-|AIza)[a-z0-9_-]{8,}/i;
    const receipt = /(?:会话尾号|模型回执|执行回执|私钥|X-AW-Token|X-AW-Session|X-Demo)[ \t]*\S|awdesk_\d+\s*=|\/entry#[DM]\.[a-z0-9_-]+|job\|W-\d+\|\d+\|[0-9a-f]{64}\||aw\.department\.(?:task|result)\.v\d+/i;
    const assignment = /(?:input_tokens|output_tokens|proof|receipt|access[_-]?token|refresh[_-]?token|token|api[ _-]?key|secret|password|passwd|authorization|cookie|session[_-]?id|thread[_-]?id|密钥|口令|密码|令牌|凭据)["']?\s*[:=]/i;
    let text = raw.normalize('NFKC');
    for (let depth = 0; depth <= 3; depth++) {
      if ([drive, path, unix, embedded, secret, receipt, assignment].some((pattern) => pattern.test(text))) return true;
      if (depth === 3 || !/%[\da-f]{2}/i.test(text)) break;
      // Decode only byte runs so a literal percent elsewhere cannot hide an encoded path.
      try {
        text = text.replace(/(?:%[\da-f]{2})+/gi, decodeURIComponent).normalize('NFKC');
      } catch {
        return true;
      }
    }
    return false;
  }
  function provenanceProject(c) {
    const name = state.project?.name || '';
    const provenance = (title) => `源自项目《${title}》· ${c.code}@r${c.rev}`;
    return isPrivateProvenanceText(name) || isPrivateProvenanceText(provenance(name))
      ? provenance(project().slice(0, 10)) : provenance(name);
  }
  function conversionSource(source, provenance) {
    const prior = String(source || '').split('\n').filter((line) => line.trim() !== provenance).join('\n').trim();
    if (prior.length <= 2000 && prior.endsWith(provenance)) return prior;
    return [short(prior, 2000, 1999 - provenance.length, '').trim(), provenance].filter(Boolean).join('\n');
  }
  function openCard(id, citedRev) {
    return showCard(id, false, pmic ? Number(citedRev) : 0);
  }
  async function showCard(id, edit, citedRev = 0) {
    const current = guardUI(true), data = await get('history', { id });
    if (!current()) return;
    const c = data.history.at(-1);
    let head = state.cards.find((item) => item.id === id);
    if (edit && (!head || head.rev !== c.rev)) {
      await refresh(project(), true);
      if (!current()) return;
      head = state.cards.find((item) => item.id === id);
      if (!head || head.rev !== c.rev) return tell('知识卡版本已变化，请重新打开最新版。');
    }
    if (companion && !closeSubPanel()) return;
    if (head?.library) c.library = head.library;
    if (head?.shared && !c.shared) Object.assign(c, { shared: true, domain: c.domain || head.domain });
    const needsRecheck = c.state !== 'active' || Boolean(c.stale);
    const warning = needsRecheck ? '原卡待核或需复查。复用前须重新核验原始依据和适用条件。' : '';
    if (edit === 'absorb' && canAbsorb(c)) {
      const { title, kind, body, tags } = c;
      const prefix = '[原项目卡状态：待核或需复查 · 复用前须重新核验]';
      let scope = c.scope || '';
      if (needsRecheck && !scope.startsWith(prefix)) scope = prefix + '\n' + scope;
      if (scope.length > 2000) scope = short(scope, 1999, 1999);
      const source = conversionSource(c.source, provenanceProject(c));
      return cardEditor({ library: 'personal', title, kind, body, scope, source,
        tags: pmic ? conversionTags(c, reusableTags(tags), true) : tags }, { original: c, warning });
    }
    if (edit === 'promote' && cardLibrary(c) === 'personal' && c.state !== 'retired') {
      if (projectReadOnly()) return tell(readOnlyHint);
      const { title, kind, body, scope, tags, pinned } = c;
      const source = conversionSource(c.source, `源自本人知识 ${c.code}@r${c.rev}`);
      return cardEditor({ library: 'project', title, kind, body, scope, source, pinned,
        tags: pmic ? conversionTags(c, reusableTags(tags), true) : tags }, { original: c, warning });
    }
    const editor = pmic && isSpecBaselineCard(c) ? specEditor : cardEditor;
    if (edit === 'propose' && canProposeChange(c)) return editor(c);
    if (edit === true && cardWritable(c) && c.state !== 'retired') return editor(c);
    const cards = new Map(state.cards.map((c) => [c.id, c]));
    const code = (x) => cards.get(x)?.code || '已缺失';
    const paths = data.impact
      .map(
        (p) =>
          `<li>${p.direct ? '直接' : '间接'} · ${p.path.map((k) => h(code(k))).join(' → ')}　${btn('card', short(p.title, 60), p.id, 'textlink')}</li>`,
      )
      .join('');
    const blocked = c.state === 'retired' || !cardWritable(c);
    const historical = Number.isSafeInteger(citedRev) && citedRev > 0 && citedRev !== c.rev;
    const notice = historical ? note(`引用版本 R${citedRev} · 当前版本 R${c.rev}` +
      (data.history.some((v) => v.rev === citedRev) ? '，下方修订记录已标出引用原文。' : '，当前记录缺少所引版本，请核对来源。'), true) : '';
    const desc = `${notice}<div class="row"><div class="cardline">${libraryBadge(c)}${tag(kindLabel(c))}${statusCard(c)}${team.cardFlag(c)}${c.pinned ? tag('固定') : ''}</div><span class="mono">R${h(c.rev)} · ${h(smallDate(c.at))}</span></div>
 ${c.stale ? note(c.staleReasons.map((s) => short(s, 200)).join(' / '), true) : ''}
 ${c.revalidatedRev ? note('R' + c.revalidatedRev + ' 起由工程师重验，原回执仅供追溯。') : ''}
 ${clamp(c.body, 'card:' + id + ':' + c.rev, 6)}
 ${[
   ['适用条件与例外', c.scope],
   ['来源与证据', c.source],
   ['作出判断的理由', c.reason],
   ['标签', c.tags.join(' · ')],
 ]
   .map(([k, s]) => (s ? `<div><h3>${k}</h3>${clamp(s, 'card:' + id + ':' + k, 4, 'div', 'muted wrap')}</div>` : ''))
   .join('')}
 <section><h3>引用了什么</h3><div class="hero-act">${c.refs.map((x) => btn('card', code(x.id) + ' · R' + x.rev, x.id, 'mini', pmic ? 'data-rev="' + h(x.rev) + '"' : '')).join('') || '<span class="muted">无显式上游引用</span>'}
 ${c.sourceKey?.startsWith('review|') ? btn('reviewOpen', '回看工程材料与历次意见', c.sourceKey.split('|')[1], 'mini') : ''}${c.sourceJob || c.sourceKey?.startsWith('job|') ? '<span class="mono">' + h(c.sourceKey?.split('|')[1] || c.sourceJob) + '</span>' : ''}</div></section>
 <section><h3>改动后需要复查 · ${data.impact.length} 张卡 / ${data.affected.length} 轮工作</h3><ol>${paths}</ol>
 ${data.affected.map((row) => `<div class="lineage">${row.direct ? '直接引用' : '关联依据'} · ${btn('run', short(row.task, 70), row.id, 'textlink')} ${row.stale ? tag('需复查', 'warn') : ''}</div>`).join('')}
 ${!paths && !data.affected.length ? '<p class="muted">目前没有登记的下游引用。</p>' : ''}</section>
 <details${historical ? ' open' : ''}><summary>完整修订记录 · ${data.history.length} 版</summary>${[...data.history]
   .reverse()
   .map(
     (v) =>
       `<div class="lineage${historical && v.rev === citedRev ? ' cited-revision' : ''}"><b>R${h(v.rev)}</b> · ${h(smallDate(v.at))} · ${h(labels[v.state])}<p>${h(v.reason || '首记')}</p><p class="wrap">${h(v.body)}</p><p>${h(v.scope)}　${h(v.source)}</p></div>`,
   )
   .join('')}</details>
 <div class="buttonbar">
 ${absorbButton(c)}${promoteButton(c)}
 ${canProposeChange(c) ? btn('proposeCardEdit', '提议修订 / 补充到项目知识', id, 'primary') +
    btn('proposeCardRetire', '提议撤回', id, 'danger', 'data-rev="' + h(c.rev) + '"') : ''}
 ${blocked ? '' : btn('edit', c.stale ? '重验修订' : '修订或采纳', id, 'primary')}
 ${!blocked ? btn('retire', '撤回', id, 'danger', 'data-rev="' + h(c.rev) + '"') : ''}
 ${!blocked && cardLibrary(c) === 'project' && state.collab?.enabled && canApproveKnowledge() && c.state === 'active' && !c.stale && !c.shared ? btn('teamCard', '同步给协同团队', id, 'secondary', 'data-rev="' + h(c.rev) + '"') : ''}
 ${c.state === 'active' && !c.stale ? btn('useCard', '用于新任务', id, '',
   pmic && cardLibrary(c) === 'personal' ? 'data-rev="' + h(c.rev) + '"' : '') : ''}
 ${canDistillNote(c) ? btn('distill', '整理这条意见', id) : ''}</div>`;
    modal(c.code + ' · ' + c.title, desc);
    $('panelForm').dataset.cardid = id;
    return true;
  }
  function cardAtRevision(id, rev) {
    const c = card(id);
    if (!c || c.rev !== rev || !cardWritable(c) || c.state === 'retired')
      throw Error('知识卡版本或归属已变化，请关闭并重新打开，核对最新版后再操作。');
    return c;
  }
  function retire(id, rev, proposal = false) {
    function checked() {
      if (!proposal) return cardAtRevision(id, rev);
      const live = card(id);
      if (live?.rev !== rev || !canProposeChange(live)) throw Error('知识卡版本或归属已变化，请重新核对。');
      return live;
    }
    const c = checked();
    const preview = readingPanel() ? '' :
      `<div class="lineage"><b>${h(c.code + ' · ' + c.title)}</b><p class="wrap">${h(short(c.body || c.excerpt || '', 240))}</p></div>`;
    const form = subModal(
      (proposal ? '提议撤回 ' : '撤回 ') + c.code + ' · R' + rev,
      preview + note('撤回后保留历史，引用它的下游卡与成果需复查。该版不能直接恢复。', true) +
        field('原因', 'reason', '', 1000, '说明为什么不能继续使用', 2, true),
      proposal ? '提交撤回提案' : '确认撤回',
      async (fd, f) => {
        checked();
        const command = proposal ? { action: 'proposeCard', op: 'retire', targetId: id, baseRev: rev } : { action: 'retire', id, rev };
        const result = await mutation({ ...command, reason: fd.get('reason') }, (f.dataset.rid ||= uid()));
        close();
        await refresh(project(), true);
        if (pmic && result?.pending) toast(pendingChange);
        else toast(proposal ? '已提交撤回提案，核准后自动全员同步。' : '已撤回。');
      },
      { quoteTarget: 'reason' },
    );
    if (pmic && form) bindReasonPresets(form, 'reason', () =>
      isSpecBaselineCard(c) ? reasonPresets.retireSpec : reasonPresets.retireKnowledge);
  }
  let draftText = '',
    suggestTimer = 0,
    advice = {};
  const quickAdvice = (result) => pmic && result.kind === 'question' ? { ...result, kind: 'note' } : result;
  const quickSaveLabel = () => pmic && isSpecBaselineCard(advice) ? '存为待核规格' : '存为待核知识';
  function initQuick() {
    const box = $('captureText'), form = $('captureForm');
    if (!box) return;
    bindProject(form);
    box.value = draftText;
    box.oninput = () => {
      if (!boundToProject(form)) return;
      draftText = box.value;

      advice = {};
      if (pmic) $('saveNote').textContent = quickSaveLabel();
      clearTimeout(suggestTimer);
      $('captureHint').hidden = true;
      const old = draftText,
        pid = project(),
        epoch = projectEpoch;
      if (!old.trim()) return;
      suggestTimer = setTimeout(async () => {
        try {
          if (!boundToProject(form) || project() !== pid || projectEpoch !== epoch) return;
          const result = await post({ action: 'suggest', projectId: pid, body: old });
          if (!boundToProject(form) || form.dataset.busy || box.value !== old) return;
          advice = quickAdvice(result);
          if (pmic) $('saveNote').textContent = quickSaveLabel();
          $('captureHint').innerHTML =
            `<div class="row"><span class="tiny">本机建议　${tag(kindLabel(advice), 'info')} ${(
              result.tags || []
            )
              .slice(0, 5)
              .map((v) => tag(v))
              .join(
                ' ',
              )}</span></div>${result.warning ? '<p class="tight amber">' + h(result.warning) + '</p>' : ''}${result.related
              .slice(0, 3)
              .map(
                (c) =>
                  '<p class="tight">' +
                  h(c.why) +
                  ' · ' +
                  btn('card', short(c.title, 48), c.id, 'textlink') +
                  '</p>',
              )
              .join('')}`;
          $('captureHint').hidden = false;
        } catch {}
      }, 350);
    };
    box.onkeydown = (ev) => {
      if (ev.ctrlKey && ev.key === 'Enter' && !ev.isComposing) {
        ev.preventDefault();
        $('captureForm').requestSubmit();
      }
    };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      if (!boundToProject(form)) return tell(projectHint);
      const pid = project(),
        body = box.value.trim(),
        generation = projectEpoch;
      if (!body || $('saveNote').disabled) return;
      clearTimeout(suggestTimer);
      const affected = pendingCaptures.get(pid);
      if (affected?.busy) return toast('上一条记录正在保存。');
      // Keep a request intact across a failed response, rerender or navigation.
      const pending =
        affected?.input.body === body
          ? affected
          : {
              rid: uid(),
              input: {
                action: 'capture',
                body,
                kind: advice.kind || 'note',
                tags: advice.tags || [],
                title: advice.title || '',
                scope: advice.scope || '',
                state: 'draft',
              },
            };
      pendingCaptures.set(pid, pending);
      pending.busy = true;
      const frm = ev.currentTarget,
        button = $('saveNote');
      frm.dataset.busy = '1';
      button.disabled = true;
      const current = () => pid === project() && generation === projectEpoch;
      try {
        const data = await mutation(pending.input, pending.rid);
        pendingCaptures.delete(pid);
        if (!current()) return;
        if (draftText.trim() === body) {
          draftText = '';
          advice = {};
          if (box.isConnected) box.value = '';
        }
        await refresh(pid, true);
        if (current()) toast(data.code + (pmic && isSpecBaselineCard(pending.input)
          ? ' 已存入「目标与规格」待核，不会自动生效。' : ' 已存为待核意见，不会自动生效。'));
      } catch (e) {
        if (current())
          tell(e instanceof TypeError ? '回执未到。恢复连接后，可用相同内容重试，不会重复建卡。' : e.message);
      } finally {
        delete frm.dataset.busy;
        pending.busy = false;
        button.disabled = false;
      }
    };
  }

  function fixedBasis(c) {
    if (!pmic) return c.pinned || c.kind === 'rule';
    return cardLibrary(c) === 'project' && (c.pinned || ((c.kind === 'rule' || c.kind === 'target') && isSpecBaselineCard(c)));
  }
  function sourceBadge(c) {
    if (!pmic) return '';
    const source = card(c.id) || c;
    return tag(c.sourceLabel || (cardLibrary(source) === 'personal' ? '本人跨项目知识' :
      isSpecBaselineCard(source) ? '规格硬边界' : '项目模块经验'), 'info');
  }
  const leanPmicTier = (d) => pmic && ['module', 'subblock_opt'].includes(d?.taskTier);
  function isGlobalChipRedline(c) {
    const tags = c.tags || [];
    // Test conditions in the body and scope often mention chip-wide temperature limits.
    return tags.some(isPdkTag) || tags.includes('器件选型表') ||
      /绝对最大|耐压|极限|推荐工作范围|供电范围|工作与存储温度|温度红线|结温|存储温度|ESD|闩锁/i.test([c.title, ...tags].join(' '));
  }
  function estimateMandatoryChars(d) {
    let chars = 420 + JSON.stringify(state.project?.goal || '').length +
      JSON.stringify((d?.task || '') + (d?.accept ? '\n本轮验收要求 ' + d.accept : '')).length +
      (d?.basis ? 3600 : 0);
    const pid = project(), include = new Set(d?.include), exclude = new Set(d?.exclude), notes = new Set(d?.notes);
    const active = new Map(), counterexamples = new Map(), mandatory = new Set();
    const focus = leanPmicTier(d) ? inferPmicModules({
      title: [d.task, d.accept, ...(d.subtasks || []).map((s) => s.title + ' ' + s.goal)].join(' '), tags: d.tags,
    }) : null;
    if (focus) chars += 900; // Module architecture contract.
    for (const c of state.cards) {
      const personal = pmic && cardLibrary(c) === 'personal';
      if (personal ? !include.has(c.id) && !notes.has(c.id) : c.projectId !== pid) continue;
      if (personal && d.personalIncludeRevs && d.personalIncludeRevs.get(c.id) !== String(c.rev)) continue;
      if (pmic && isLocalOnlyCard(c) && !include.has(c.id) && !notes.has(c.id)) continue;
      if (c.stale || c.staleReasons?.length || exclude.has(c.id)) continue;
      if (c.state === 'draft' && c.origin === 'human' && notes.has(c.id)) mandatory.add(c);
      if (c.state !== 'active') continue;
      active.set(c.id, c);
      if (focus) {
        if (include.has(c.id) || notes.has(c.id) || c.pinned || c.tags?.includes('器件选型表') ||
            (isSpecBaselineCard(c) && (isGlobalChipRedline(c) || inferPmicModules(c).some((m) => focus.includes(m)))))
          mandatory.add(c);
      } else if (fixedBasis(c) || include.has(c.id)) mandatory.add(c);
      if (c.kind === 'counterexample') {
        for (const ref of c.refs || []) {
          if (!counterexamples.has(ref.id)) counterexamples.set(ref.id, []);
          counterexamples.get(ref.id).push({ card: c, rev: ref.rev });
        }
      }
    }
    // Set iteration also visits newly discovered dependencies, once per card.
    for (const c of mandatory) {
      for (const ref of c.refs || []) {
        const target = active.get(ref.id);
        if (target && target.rev === ref.rev) mandatory.add(target);
      }
      for (const { card, rev } of counterexamples.get(c.id) || []) {
        if (rev === c.rev) mandatory.add(card);
      }
      // List snapshots provide only the first 300 characters and the total length.
      const body = c.body ?? c.excerpt ?? '';
      const omitted = c.body == null ? Math.ceil(Math.max(0, (c.chars || 0) - [...body].length) * 1.05) : 0;
      chars += 96 + (String(body).startsWith(c.title || '') ? 0 : JSON.stringify(c.title || '').length) +
        JSON.stringify(c.source || '未登记').length + JSON.stringify(c.scope || '未注明，须核实').length +
        JSON.stringify(body).length + omitted + (c.reason ? 6 + JSON.stringify(c.reason).length : 0) +
        (c.refs?.length || 0) * 14;
    }
    // Count only the directory line for specs not already included through dependencies.
    if (focus) for (const c of active.values()) {
      if (!mandatory.has(c) && isSpecBaselineCard(c)) chars += 35;
    }
    return chars;
  }
  function recommendedTaskBudget(d, floor = DEFAULT_CONTEXT_BUDGET) {
    const mandatoryChars = estimateMandatoryChars(d);
    if (leanPmicTier(d)) return Math.min(MAX_CONTEXT_BUDGET, Math.max(3600, Math.ceil((mandatoryChars + 1200) / 100) * 100));
    const budget = mandatoryChars + 1200 > floor ? Math.ceil((mandatoryChars + 1600) / 500) * 500 : floor;
    return Math.min(MAX_CONTEXT_BUDGET, Math.max(MIN_CONTEXT_BUDGET, budget));
  }
  function defaultTask(flow = 'design') {
    return {
      flow,
      ...(pmic && flow !== 'distill' ? { maturityStage: 'm1' } : {}),
      task: '',
      accept: '',
      budget: recommendedTaskBudget({ flow, task: '', accept: '', include: [], exclude: [], notes: [] }),
      researcher: 'feasibility',
      workers: pmic ? ['design'] : ['architect', 'design'],
      include: [],
      exclude: [],
      notes: [],
      tags: [],
    };
  }
  function inferDeliveryTarget(d, idea) {
    if (pmic && d.flow === 'design') {
      if (d.sourceBlockId || /开展\s*「[^」\n]+」\s*(?:子模块设计|M[1-4]\b)/.test(d.task || ''))
        return d.taskTier === 'subblock_opt' ? 'analysis' : 'cards';
      if (d.activeTierPreset === 'arch_route_eval' || d.taskTier === 'subblock_opt') return 'analysis';
      if (d.taskTier === 'system') return 'architecture';
      if (d.taskTier === 'module') return 'cards';
    }
    // A previous architecture title in the relay header is not a request for another architecture.
    const task = pmic ? (d.task || '').replace(/^接续上一轮「.*」的下一步建议：\n/, '') : d.task || '';
    return d.flow !== 'distill' && ((d.workers || []).includes('architect') ||
      /架构|系统规划|总体|全局|模块划分|多少模块|顶层|框图/.test((idea || '') + '\n' + task))
      ? 'architecture' : 'cards';
  }
  function formDeliveryTarget(f, preferred) {
    const { flow, task, roughIdea } = f.elements;
    if (flow.value === 'distill') return 'cards';
    if (preferred === 'architecture' || preferred === 'cards' || (pmic && preferred === 'analysis')) return preferred;
    const workers = flow.value === 'design' ?
      [...f.querySelectorAll('[name=workers]:checked')].map((box) => box.value) : [];
    return inferDeliveryTarget({ flow: flow.value, task: task.value, workers,
      taskTier: f.elements.taskTier?.value, sourceBlockId: taskDraft?.sourceBlockId, activeTierPreset: f._activeTierPreset }, roughIdea.value);
  }
  function updateDeliveryTarget(f, suggested) {
    if (!pmic || planDraft.targetCustom || f.elements.flow.value === 'distill') return;
    const tiered = f.elements.flow.value === 'design' && (f.elements.taskTier?.value || f._activeTierPreset === 'arch_route_eval');
    const preferred = tiered ? undefined : suggested ?? (planDraft.aiSuggestedTarget === 'analysis' ? 'analysis' : undefined);
    f.elements.deliveryTarget.value = formDeliveryTarget(f, preferred);
  }
  function skillPolicies(form) {
    const selections = {};
    for (const input of form.querySelectorAll('[data-skill-policy]')) {
      if (input.value === 'preload') (selections.preloadSkills ||= []).push(input.dataset.skillPolicy);
      if (input.value === 'exclude') (selections.excludeSkills ||= []).push(input.dataset.skillPolicy);
    }
    return selections;
  }
  // Keep source pins separate from editable prose and any model-generated plan fields.
  function taskSources({ sourceArchRev, sourceBlockId, sourceVerdict, sourceDrill }, tier = '') {
    if (!pmic) return {};
    return {
      ...(sourceArchRev != null ? { sourceArchRev } : {}),
      ...(sourceBlockId != null && tier !== 'system' ? { sourceBlockId } : {}),
      ...(sourceVerdict ? { sourceVerdict } : {}),
      ...(sourceDrill !== undefined ? { sourceDrill } : {}),
    };
  }
  // Keep the engineer's exact choices for undo, including a transient all-second-wave edit.
  function captureSubtaskSnapshot(f) {
    return [...f.querySelectorAll('[data-subtask-row]')].map((row) => ({
      worker: row.querySelector('[data-subtask-worker]').value,
      title: row.querySelector('[data-subtask-title]').value.trim(),
      goal: row.querySelector('[data-subtask-goal]').value.trim(),
      ...(row.querySelector('[data-subtask-wave]')?.value === '2' ? { wave: 2 } : {}),
    }));
  }
  function getSpec({ draft = false } = {}) {
    const f = $('flowForm');
    if (!f) return taskDraft;
    const picks = (name) => [...f.querySelectorAll('[name="' + name + '"]:checked')].map((a) => a.value);
    const val = (k) => f.elements[k].value,
      flow = val('flow');
    const policies = [...f.querySelectorAll('[data-policy]')];
    const rule = (mode) => policies.filter((x) => x.value === mode && !x.disabled).map((x) => x.dataset.policy);
    const personal = pmic ? policies.filter((el) => !el.disabled && el.value === 'include' && el.dataset.personalRev) : [];
    const keepHidden = pmic && draft;
    const withMaterials = keepHidden || flow !== 'distill';
    const subtasks = pmic && (keepHidden || flow === 'design') ? captureSubtaskSnapshot(f) : [];
    if (subtasks.length && (flow !== 'design' || f.elements.taskTier?.value === 'subblock_opt' ||
        !subtasks.some((s) => s.wave !== 2))) {
      for (const s of subtasks) delete s.wave;
    }
    return {
      flow,
      ...(pmic && withMaterials ? { maturityStage: f.elements.maturityStage?.value || 'm1' } : {}),
      task: val('task'),
      accept: val('accept'),
      budget: Number(val('budget')),
      ...(!pmic || withMaterials ? { researcher: val('researcher') } : {}),
      workers: subtasks.length ? subtasks.map((s) => s.worker) : keepHidden || flow === 'design' ? picks('workers') : [],
      ...(subtasks.length ? { subtasks, ...(f.elements.taskTier?.value ? { taskTier: f.elements.taskTier.value } : {}) } : {}),
      tags: listText(val('tags')),
      include: rule('include'),
      exclude: rule('exclude'),
      ...(keepHidden ? { personalIncludeRevs: new Map(personal.map((el) => [el.dataset.policy, el.dataset.personalRev])) } : {}),
      ...(!draft && personal.length ? {
        includeRevs: Object.fromEntries(personal.map((el) => [el.dataset.policy, Number(el.dataset.personalRev)])),
      } : {}),
      notes: picks('notes'),
      ...(pmic && (draft || flow !== 'distill') ? skillPolicies(f) : {}),
      ...(pmic ? { deliveryTarget: keepHidden ? val('deliveryTarget') : formDeliveryTarget(f, val('deliveryTarget')) } : {}),
      ...(taskDraft?.demandId && withMaterials ? { demandId: taskDraft.demandId } : {}),
      ...taskSources(taskDraft || {}, subtasks.length ? f.elements.taskTier?.value || '' : ''),
      ...(pmic && taskDraft?.replacesRunId && planDraft.replacesRunId ? { replacesRunId: planDraft.replacesRunId } : {}),
      ...(keepHidden ? { draftSystemRoots: val('systemRoots') } : {}),
      ...(withMaterials && f.elements.authorizeSystem.checked
        ? { systemRoots: val('systemRoots').split(/\r?\n/).map((s) => s.trim()).filter(Boolean) }
        : {}),
      ...(withMaterials && val('basis') ? { basis: val('basis') } : {}),
    };
  }
  function referenceKey(d) {
    return [d.id, d.rev, d.sha, d.state].join('|');
  }
  const sandboxKey = (s) => [s.id, s.rev, s.sha, 'sandbox'].join('|');
  function drawingPicker(d) {
    const docs = reviewData.items.filter((i) => i.state !== 'approved' || i.isCurrent);
    const sandboxes = reviewData.sandboxes || [];
    const stale = d.basis && !docs.some((i) => referenceKey(i) === d.basis) &&
      !sandboxes.some((s) => sandboxKey(s) === d.basis);
    return (
      '<div id="materialRow"><label class="form-group"><span>工程参考材料 · 可选</span><select name="basis">' +
      option('', '本轮不带工程图纸', d.basis || '') +
      (stale ? option(d.basis, '原材料已经变化，请重新选择', d.basis) : '') +
      docs
        .map((i) =>
          option(
            referenceKey(i),
            (i.origin === 'peer' ? team.owner(i) + ' · 只读 · ' : '') + i.subject + ' · V' + i.major + ' r' + i.rev + ' · ' + labels[i.state] + ' · ' + i.sha.slice(0, 10),
            d.basis,
          ),
        )
        .join('') +
      sandboxes.map((s) => option(
        sandboxKey(s),
        '本机验证/微调沙盒 · ' + sandboxDomains()[s.domain] + ' · ' + s.subject + ' · r' + s.rev + ' · ' + s.sha.slice(0, 10),
        d.basis,
      )).join('') +
      '</select></label><p class="notice-text">模型只接收下步预览中的参数、网络及验证摘要。原图与波形留在本地，作为岗位交付网页的输入参考。</p></div>'
    );
  }
  function planSummary() {
    const { result, doc } = planDraft;
    const count = doc?.candidateCards?.length || 0;
    const report = doc ? `<div class="doc-ingest-preview">${docReport(doc, false)}
      ${doc.imported ? tag(pmic ? '已存入本项目规格与边界' : '已存为本项目待核卡', 'info') : count ?
        btn('importPlanDocCards', pmic ? '将提炼的 ' + count + ' 条规格与边界存入「目标与规格」' :
          '将提取的 ' + count + ' 条指标存为本项目待核卡', '', 'secondary mini') : ''}</div>` : '';
    if (!result) return report;
    const { source, engine, rationale, warning } = result;
    const label = /template|offline|fallback/i.test(source) ? '离线模板草稿' :
      'AI 已整理细节方案' + (engine ? '（' + engine + '）' : '');
    return `${report}<strong>${h(label)}</strong>${rationale ? '<p>' + h(rationale) + '</p>' : ''}
      ${warning ? '<p class="amber">' + h(warning) + '</p>' : ''}
      <p>${pmic ? '核对下方方案后，可点击「预览工作包」或「直接派工」。' :
        '请在下方直接确认或手动修补细节，无误后点击「预览各岗工作包」派工。'}</p>
      <div class="row plan-quick-actions">${btn('jumpFlowDetail', '↓ 查看下方细节方案', '', 'secondary mini')}${btn('quickPreviewFlow', '直接预览各岗工作包 →', '', 'primary mini')}</div>`;
  }
  function planComposer() {
    return `<section id="planComposer" class="panel strong stack" aria-labelledby="planHeading">
      <h2 id="planHeading"><label for="roughIdea">${pmic ? '① 设计任务' : '先说大概想法 · AI 整理细节方案'}</label></h2>
      <textarea id="roughIdea" name="roughIdea" maxlength="4000" rows="3" placeholder="${pmic ? '例如 4.5~18V 输入、1.2V/3A 同步 Buck 环路补偿与效率预算' : '用几句话说个大概即可，例如：版图完成后 40~60V 输入、48V 输出做后仿发现启动过冲偏大，想结合当前电路与寄生排查原因并给出微调方案…'}">${h(planDraft.idea)}</textarea>
      <label class="form-group"><span>补充修补意见 · 可选</span>
        <input type="text" id="planTweak" maxlength="2000" value="${h(planDraft.tweak)}" placeholder="对下方方案还有补充要求？例如：加上版图岗，验收增加 -40~125°C 相位裕度 ≥ 55°"></label>
      <div class="row"><small class="muted">也可直接填写下方方案。${pmic ? '直接派工时会合并顶部补充内容，授权本地目录时需先核对范围。' :
        '预览并确认后才会派工。'}</small>
        <label class="doc-upload-btn" tabindex="0" for="planDocInput">📄 上传 Word / PDF 指标与需求文档</label>
        <input id="planDocInput" type="file" accept="${docTypes}" hidden>
        <button type="button" class="primary" id="draftPlanBtn" data-do="draftPlan">AI 整理细节方案</button></div>
      ${docNotice}
      <div id="planSummary" role="status">${planSummary()}</div>
    </section>`;
  }
  const flowChoice = (k, id, on, s) =>
    `<label class="check"><input type="checkbox" value="${h(id)}" name="${k}" ${on ? 'checked' : ''}><span>${h(s)}</span></label>`;
  function canDistillNote(c) {
    return c?.state === 'draft' && c.origin === 'human' && !c.stale &&
      (!pmic || (!isRefInventoryCard(c) && isProjectExperience(c)));
  }
  function flowNotes(selected) {
    const drafts = state.cards.filter(canDistillNote);
    return `<summary>未核的人工意见 · ${drafts.length} 条，仅选中项随本轮发送</summary>
      <div class="sourceList">${drafts.map((c) => flowChoice('notes', c.id, selected.includes(c.id), c.code + ' · ' + short(c.title, 120))).join('') || '<p class="muted">没有可选的未核人工意见。</p>'}</div>`;
  }
  const basisLabel = (c) => c.code + ' · ' + short(c.title, 48);
  function syncPersonalPolicies() {
    // The form can remain mounted while the engineer types through a background refresh.
    const policies = document.querySelectorAll('#flowForm [data-personal-rev]');
    if (!policies.length) return updatePackageSummary();
    const live = new Map(state.cards.filter((c) => cardLibrary(c) === 'personal' &&
      c.state === 'active' && !c.stale).map((c) => [c.id, c]));
    for (const policy of policies) {
      const c = live.get(policy.dataset.policy);
      policy.disabled = !c;
      if (c && policy.dataset.personalRev === String(c.rev)) continue;
      if (policy.value === 'include') policy.value = 'auto';
      if (c) {
        policy.dataset.personalRev = String(c.rev);
        policy.previousElementSibling.textContent = basisLabel(c);
      }
    }
    updatePackageSummary();
  }
  function basisPicker(d, cards, title, personal = false) {
    const open = pmic ? d.include.some((id) => cards.some((c) => c.id === id)) : d.include.length;
    const choices = personal ? [['auto', '默认不自动带入'], ['include', '手动随包带入'], ['exclude', '本轮排除']] :
      [['auto', '按相关性'], ['include', '必须带入'], ['exclude', '本次排除']];
    const rows = cards.map((c) => {
      const current = !personal || !d.personalIncludeRevs || d.personalIncludeRevs.get(c.id) === String(c.rev);
      const selected = current && d.include.includes(c.id) ? 'include' : d.exclude.includes(c.id) ? 'exclude' : 'auto';
      const tierSpec = pmic && isSpecBaselineCard(c) && !c.pinned && !isGlobalChipRedline(c) && selected !== 'include';
      const policy = fixedBasis(c) ? (tierSpec ? '<span class="chip ok" data-tier-spec>常驻必带</span>' :
        tag(!pmic ? '常驻' : isSpecBaselineCard(c) ? '常驻必带' : '项目固定', 'ok')) +
        (pmic && selected === 'include' ? `<input type="hidden" data-policy="${h(c.id)}" value="include">` : '') :
        `<select aria-label="${h(c.code)} 纳入方式" data-policy="${h(c.id)}"${personal ? ` data-personal-rev="${h(c.rev)}"` : ''}>
          ${choices.map(([k, v]) => option(k, v, selected)).join('')}</select>`;
      return `<div class="row lineage"><span>${h(basisLabel(c))}</span>${policy}</div>`;
    }).join('');
    return `<details ${open ? 'open' : ''}><summary>${title} · ${cards.length} 条</summary>
      ${personal ? '<p class="notice-text">新作业默认不外发。手动随包带入的本人卡在同项目接力时沿用，升版后需重新选择。</p>' : ''}
      <div class="sourceList">${rows || '<p>暂时没有现行依据。</p>'}</div></details>`;
  }
  function skillPicker(d) {
    const skills = (state.skills || []).filter((s) => s.enabled);
    if (!skills.length) return '';
    const choices = [['auto', '允许 AI 员工按需调用'], ['preload', '本轮预载技能全文'], ['exclude', '本轮禁用']];
    const rows = skills.map((s) => {
      const selected = d.preloadSkills?.includes(s.id) ? 'preload' : d.excludeSkills?.includes(s.id) ? 'exclude' : 'auto';
      return `<div class="skill-item">
        <div><strong>${h(s.name)}</strong> <small class="muted">R${h(s.rev)} · ${h(skillScope(s))}</small>
          <p class="muted">${h(s.description)}</p></div>
        <select aria-label="${h(s.name)} 本轮技能策略" data-skill-policy="${h(s.id)}">
          ${choices.map(([key, label]) => option(key, label, selected)).join('')}</select>
        </div>`;
    });
    return `<details id="skillPolicies" ${d.preloadSkills?.length || d.excludeSkills?.length ? 'open' : ''}>
      <summary>全局模型技能 · AI 员工可调用 · ${skills.length} 项</summary>
      <p class="notice-text">只对适用岗位生效。每轮最多预载 8 项、排除 64 项。每岗预载正文合计上限 12,000 字。</p>
      <div class="sourceList">${rows.join('')}</div></details>`;
  }
  function deliveryTargetPicker(d) {
    const target = planDraft.targetCustom ? planDraft.deliveryTarget : d.deliveryTarget || inferDeliveryTarget(d, planDraft.idea);
    const choice = (value, title, description) =>
      `<label class="choice"><input type="radio" name="deliveryTarget" value="${value}" ${value === target ? 'checked' : ''}>
        <span><b>${title}</b><small>${description}</small></span></label>`;
    return `<fieldset id="deliveryTargetRow" ${d.flow === 'distill' ? 'hidden' : ''}><legend>本轮产出归宿</legend>
      <div class="checks">
        ${choice('architecture', '系统级架构总览 → 汇入「项目架构」', '四本系统总账、Verilog-A 模型、模块定量任务书与信号流框图')}
        ${choice('cards', '模块级设计经验 → 提炼「小型知识卡」入库', '提炼 1～6 张 200～700 字原子知识卡进知识库待核')}
        ${choice('analysis', '专项分析与核算 → 仅交付结论（不自动建卡）', '省去知识岗摘卡等待，执行岗 + 独立论证直接交付报告，后续按需提取')}
      </div></fieldset>`;
  }
  const pmicFlowOptions = {
    design: ['架构、电路与版图设计复核', '比选路线、分解指标或推导器件参数，独立验算设计裕量'],
    technical: ['架构与课题预研', '比较拓扑、指标分配与可行性风险'],
    distill: ['评审纪要与规格提炼', '归纳评审记录，提取待核条件与结论'],
  };
  function tierPresetButtons(d, activeKey = '', hasUndo = false) {
    return tierPresets.map(([key, label]) => btn('applyTierPreset', label, key, 'mini secondary' + (key === activeKey ? ' sel' : ''),
      `aria-pressed="${key === activeKey}" style="max-width:100%;white-space:normal"`)).join('') +
      (d.subtasks?.length ? btn('clearSubtasks', '⚙ 切回按岗位勾选', '', 'mini ghost') : '') +
      (hasUndo ? `<div class="pmic-tier-undo">${btn('undoTierPreset', '↶ 撤销预设覆盖，恢复刚才的手写子任务', '', 'plain mini')}</div>` : '');
  }
  function taskTierLabel(d) {
    return isArchRouteEval(d) ? 'L1 架构选型 · 多架构路线定量比选' : tierLabels[d.taskTier] || d.taskTier || tierLabels.subblock_opt;
  }
  function renderRdAssignment(d) {
    if (!pmic || !d.subtasks?.length)
      return `<div class="cols">${roleIds.map((id) => flowChoice('workers', id, d.workers.includes(id), role(id).name + ' · ' + role(id).role)).join('')}</div>`;
    const wavePicker = (item) => ['system', 'module'].includes(d.taskTier)
      ? `<select data-subtask-wave aria-label="执行梯队">
          ${option(1, '第 1 梯队 · 底座先行', Number(item.wave || 1))}
          ${option(2, '第 2 梯队 · 吃第1梯队实参', Number(item.wave || 1))}
        </select>` : '';
    return `<input type="hidden" name="taskTier" value="${h(d.taskTier || 'subblock_opt')}">
      <div class="row" data-task-tier-label>${tag(taskTierLabel(d), 'info')}</div>
      <div id="pmicSubtaskList" class="stack compact">${d.subtasks.map((item, i) => `
        <div class="lineage"><div class="row" data-subtask-row="${i}">
          <select aria-label="并行执行岗 ${i + 1} 执行座次" data-subtask-worker style="flex:1 1 14em">${roleIds.map((id) => option(id, role(id).name + ' · ' + role(id).role, item.worker)).join('')}</select>
          ${wavePicker(item)}
          <input type="text" aria-label="并行执行岗 ${i + 1} 子任务或方案名" data-subtask-title maxlength="80" value="${h(item.title)}" placeholder="模块 / 子支路 / 竞标方案名称" required style="flex:2 1 18em">
          <button type="button" class="mini ghost" data-do="removeSubtask" data-key="${i}" ${d.subtasks.length <= 1 ? 'disabled' : ''}>移除</button>
          <input type="text" aria-label="并行执行岗 ${i + 1} 具体聚焦目标" data-subtask-goal maxlength="600" value="${h(item.goal)}" placeholder="本执行岗具体执行范围与定量核算目标" required>
        </div></div>`).join('')}</div>
      <div class="row"><button type="button" class="mini secondary" data-do="addSubtask" ${d.subtasks.length >= 6 ? 'disabled' : ''}
        style="max-width:100%;white-space:normal">＋ 增加 1 个并行执行岗（${d.subtasks.length} / 6）</button></div>`;
  }
  function replaceRdAssignment(f, nextDraft, activeKey = '', hasUndo = false) {
    f._activeTierPreset = activeKey;
    if (!hasUndo) f._prevRdAssignment = null;
    f.querySelector('#rdAssignmentBody').innerHTML = renderRdAssignment(nextDraft);
    f.querySelector('#pmicTierPresets').innerHTML = tierPresetButtons(nextDraft, activeKey, hasUndo);
  }
  function snapshotRdAssignment(f) {
    const { taskTier, researcher, accept, sourceBlockId } = getSpec({ draft: true });
    const subtasks = captureSubtaskSnapshot(f);
    if (subtasks.length) f._prevRdAssignment = { taskTier, subtasks, researcher, accept, sourceBlockId, activePreset: f._activeTierPreset };
  }
  function editRdAssignment(f, action, key) {
    if (!pmic || !boundToProject(f)) return;
    const taskTier = f.elements.taskTier?.value, list = captureSubtaskSnapshot(f);
    const saveBeforeOverwrite = (message) => {
      if (!f._subtasksEdited || !list?.length) return true;
      if (!confirm(message)) return false;
      snapshotRdAssignment(f);
      return true;
    };
    if (action === 'undoTierPreset') {
      const previous = f._prevRdAssignment;
      if (!previous) return;
      if (Object.values(tierPresetAcceptance).includes(previous.accept) &&
          f.elements.accept.value === (tierPresetAcceptance[f._activeTierPreset] || ''))
        f.elements.accept.value = previous.accept;
      f.elements.researcher.value = previous.researcher;
      if (taskDraft && previous.sourceBlockId) taskDraft.sourceBlockId = previous.sourceBlockId;
      f._subtasksEdited = true;
      replaceRdAssignment(f, { ...previous, workers: previous.subtasks.map((s) => s.worker) }, previous.activePreset);
      updateDeliveryTarget(f);
      toast('已恢复替换前的子任务内容。');
    } else if (action === 'applyTierPreset') {
      const preset = tierPresets.find(([id]) => id === key);
      if (!preset) return;
      const domain = key === 'arch_route_eval' ? 'arch_eval' : key === 'opt_3layout' ? 'layout' : 'circuit';
      const assignment = pmicContextualSubtasks(preset[2], f.elements.task.value, domain);
      const accept = f.elements.accept;
      const nextAccept = Object.values(tierPresetAcceptance).includes(accept.value)
        ? tierPresetAcceptance[key] || '' : accept.value;
      if (!f._subtasksEdited && taskTier === assignment.taskTier && nextAccept === accept.value &&
          JSON.stringify(list) === JSON.stringify(assignment.subtasks)) {
        f._activeTierPreset = key;
        updateDeliveryTarget(f);
        for (const button of f.querySelectorAll('[data-do=applyTierPreset]')) {
          const active = button.dataset.key === key;
          button.classList.toggle('sel', active);
          button.setAttribute('aria-pressed', String(active));
        }
        return;
      }
      if (!saveBeforeOverwrite(f._activeTierPreset === key ?
        '当前子任务已手工修改，确认重置为「' + preset[1] + '」默认内容？（重置后可一键撤销）' :
        '切换分派预设将覆盖已手工修改的子任务目标，确认继续？（切换后可一键撤销）')) return;
      f.elements.flow.value = 'design';
      f.elements.researcher.value = assignment.researcher;
      accept.value = nextAccept;
      f._subtasksEdited = false;
      if (taskDraft && assignment.taskTier === 'system') delete taskDraft.sourceBlockId;
      replaceRdAssignment(f, assignment, key, !!f._prevRdAssignment);
      delete planDraft.aiSuggestedTarget;
      updateDeliveryTarget(f);
    } else {
      if (!list?.length) return;
      if (action === 'clearSubtasks') {
        if (!saveBeforeOverwrite('切回按岗位勾选将收起已手工修改的子任务目标，确认继续？（可一键撤销）')) return;
        const workers = [...new Set(list.map((s) => s.worker))].slice(0, 6);
        f._subtasksEdited = false;
        replaceRdAssignment(f, { workers: workers.length ? workers : ['design'] }, '', !!f._prevRdAssignment);
        updateDeliveryTarget(f);
      } else {
        if (action === 'addSubtask') {
          if (list.length >= 6) return;
          const competing = taskTier === 'subblock_opt';
          let n = list.length, title;
          do {
            const prefix = f._activeTierPreset === 'arch_route_eval' || isArchRouteEval({ taskTier, subtasks: list }) ? '路线' : '方案';
            title = competing ? `${prefix}${String.fromCharCode(65 + n)}：补充候选路线` : `并行子任务 ${n + 1}`;
            n++;
          } while (list.some((s) => s.title === title));
          list.push({ worker: list.at(-1).worker, title, goal: competing ?
            '按统一工况与基线比较候选路线，量化性能收益、功耗和面积代价，列出最小验证条件。' :
            '依上游契约核对接口边界，量化关键指标与最坏工况裕量，列出回验条件。' });
        } else {
          const index = Number(key);
          if (list.length <= 1 || !Number.isInteger(index) || !list[index]) return;
          list.splice(index, 1);
        }
        f._subtasksEdited = true;
        replaceRdAssignment(f, { taskTier, subtasks: list }, f._activeTierPreset, !!f._prevRdAssignment);
      }
    }
    // Notify an outstanding plan request that the engineer changed the assignment.
    f.dispatchEvent(new Event('input'));
    flowDirty = true;
    f.autoFitFormBudget();
    rememberTask();
  }
  function maturityPicker(d) {
    const selected = maturityOf(d) || 'm1';
    return `<fieldset id="maturityStageRow" ${d.flow === 'distill' ? 'hidden' : ''}>
      <legend>本轮迭代阶段与宽容度</legend>
      <div>${Object.entries(maturityStages).map(([value, [name, scope, tolerance]]) =>
        `<label class="choice"><input type="radio" name="maturityStage" value="${value}" ${value === selected ? 'checked' : ''}>
         <span><b>${h(name)}</b>${tag(tolerance)}<small>${h(scope)}</small></span></label>`).join('')}</div></fieldset>`;
  }
  function flowPage() {
    if (projectReadOnly()) return heading('新一轮工作', readOnlyHint);
    const d = taskDraft || defaultTask();
    const live = state.cards.filter((x) => x.state === 'active' && !x.stale);
    const warning = !state.enabled ? note(state.warning || '模型不可用。仍可预览、记录知识和审图。', true) : '';
    return (
      heading(pmic ? '新建作业' : '技术与研发', pmic ? '确认任务与验收条件后，可预览工作包或直接派工。' :
        '整理想法，确认任务与验收条件，再预览各岗工作包。') +
      `${pmic ? '' : '<div class="grid">'}<form id="flowForm" class="stack">${pmic ? warning : ''}
 ${pmic ? '<div id="workPackageSummary" aria-label="工作包摘要" role="status"></div>' : ''}
 ${planComposer()}
 <section class="panel" id="flowDetailPanel"><div class="panel-head"><h2>${pmic ? '任务边界与验收' : '本轮细节方案 · 确认与修补'}</h2><small>${h(state.project.name)} · 目标 R${state.project.rev}</small></div>
 <div class="checks">${Object.entries(flows)
   .map(
     ([id, n]) =>
       `<label class="choice"><input type="radio" name="flow" value="${id}" ${id === d.flow ? 'checked' : ''}><span><b>${pmic ? pmicFlowOptions[id][0] : n}</b><small>${pmic ? pmicFlowOptions[id][1] : id === 'design' ? '预研、研发与复核' : id === 'technical' ? '研究与独立论证' : '单次归纳为草稿'}</small></span></label>`,
   )
   .join('')}</div>
 ${d.demandId ? '<div id="linkedDemand">' + note('已关联接单任务 · ' + (state.collab.demands.find((v) => v.id === d.demandId)?.code || d.demandId)) + '</div>' : ''}
 ${pmic ? maturityPicker(d) : ''}
 <div class="stack compact">${field('本次要得到什么', 'task', d.task, 4000, '说明要解决的问题、约束、希望比较的方案和交付物。', 5, !pmic)}
 ${field('怎样才算完成', 'accept', d.accept, 1500, '给出判断依据、适用条件及能推翻结论的试验。', 2)}</div>
 ${pmic ? '<div class="row flow-step-title"><h2>② 分工与产出</h2><small id="sequenceInfo"></small></div>' + deliveryTargetPicker(d)
    : drawingPicker(d) + '</section><section class="panel"><div class="panel-head"><h2>分工与顺序</h2><small id="sequenceInfo"></small></div>'}
 <div class="stack compact"><label id="researchRow" class="form-group"><span>${pmic ? '预研岗 · 核对设计依据' : '技术中心 · 先形成依据'}</span><select name="researcher">${['research', 'feasibility'].map((id) => option(id, role(id).name + ' · ' + role(id).role + '　' + short(role(id).brief, 43), d.researcher)).join('')}</select></label>
 <div id="rdRow"><h3>${pmic ? '设计执行池 · 先导岗确定边界，1–6 个执行岗按梯队协作' : '研发中心 · 同一版研究结果并行，选 1–3 岗'}</h3>
 ${pmic ? `<div class="row buttonbar" id="pmicTierPresets" role="group" aria-label="三层拆解与多方案优中选优">${tierPresetButtons(d, planDraft.activeTierPreset, !!planDraft.prevRdAssignment)}</div>
 <div id="rdAssignmentBody">${renderRdAssignment(d)}</div>` : renderRdAssignment(d)}</div>
 <div id="graphPreview"></div></div></section>
 <section class="panel stack compact"><div class="panel-head"><h2>${pmic ? '③ 工作包与授权' : '哪些内容可以交给 AI'}</h2><small>${pmic ? '项目与本人知识' : '限当前项目'}</small></div>
 ${pmic ? drawingPicker(d) : ''}
 ${pmic ? `<details id="pmicAdvancedPackage" class="stack compact" ${(d.tags?.length || d.notes?.length || d.include?.length || d.exclude?.length || d.preloadSkills?.length || d.excludeSkills?.length || d.systemRoots) ? 'open' : ''}>
   <summary>高级工作包与只读目录设置（每岗预算 ${h(d.budget)} 字 · 规格与硬边界自动常驻）</summary>` : ''}
 <div class="cols">${field('检索标签', 'tags', d.tags.join('，'), 840, '用逗号分隔')}<label class="form-group"><span>每岗知识预算 · 字符</span><input type="number" id="budget" name="budget" min="${MIN_CONTEXT_BUDGET}" max="${MAX_CONTEXT_BUDGET}" value="${d.budget}" required></label></div>
 <p class="notice-text">${pmic ? '项目目标、现行规格指标、硬边界规则与项目固定卡自动带入。其他项目条目按相关性选取。派工前请核对本人卡和目录授权。' :
   '预算包含首轮目标、规则和检索正文，岗位指令、前置成果与中途查阅另计。模型可二次检索本项目的现行卡，本次手动排除的条目不会返回。'}</p>
 <details id="flowNotes" ${d.notes.length || d.flow === 'distill' ? 'open' : ''}>${flowNotes(d.notes)}</details>
 ${pmic ? basisPicker(d, live.filter(isSpecBaselineCard), '本项目现行规格与硬边界标尺') +
   basisPicker(d, live.filter(isProjectExperience), '本项目模块设计经验') +
   basisPicker(d, live.filter((c) => cardLibrary(c) === 'personal'), '本人跨项目知识库', true) +
   skillPicker(d) : basisPicker(d, live, '指定现行依据')}
 <details class="system-grant" id="systemRead" ${d.systemRoots ? 'open' : ''}><summary>系统级任务 · 额外开放本地目录只读权限</summary>
   ${check('authorizeSystem', '仅授权本轮各岗位按需查阅以下目录', !!d.systemRoots)}
   <div id="directoryFields">
     ${field('工程目录 · 每行一个本机绝对路径，限 1～4 个', 'systemRoots', d.draftSystemRoots ?? (d.systemRoots || []).join('\n'),
       8200, '例如 D:\\Projects\\ChipA\\Netlist', 3)}
     <p class="notice-text">预览和浏览目录只核对文件元数据。搜索与精读会检查正文。每批最多 8 个片段、24,000 字，每岗每轮最多 64,000 字。所选模型可能收到工程文件内容，请核对保密边界。</p>
   </div></details>
 ${pmic ? '</details></section>' : ''}
 <div class="row${pmic ? ' pmic-preview-bar' : ''}"><span class="muted tight">预览不调用模型${pmic ? ' · 可逐岗核对外发上下文与预算' : ''}</span>${pmic ?
    '<button class="secondary" id="preview" type="submit">预览工作包</button><button class="primary" id="directDispatch" type="button" data-do="directDispatch">⚡ 直接派工</button>' :
    '<button class="primary" id="preview" type="submit">预览各岗工作包　→</button>'}</div>${pmic ? '' : '</section>'}
 </form>` + (pmic ? '' : `<div class="stack">${goalPanel()}<section class="panel"><h2>上下文如何分配</h2>
 <div class="workflow-row"><b>始终带入</b><p>目标、现行规则、已固定内容。直接关联的反例与结论同行。</p></div>
 <div class="workflow-row"><b>按本轮取用</b><p>按岗位、标签和问题选择资料。自动检索只能辅助判断，请核对工况。</p></div>
 <div class="workflow-row"><b>交付后沉淀</b><p>知识岗提炼本轮结论，存为待核草稿。人工采纳后才能作为现行依据。</p></div></section>
 ${warning}</div></div>`)
    );
  }
  function planButtonLabel(task) {
    return task.trim() ? 'AI 按想法重新整理 / 修补方案' : 'AI 整理细节方案';
  }
  async function importPlanDocCards(form) {
    const doc = planDraft.doc;
    if (!boundToProject(form) || !doc?.candidateCards?.length || doc.imported || doc.saving) return;
    doc.saving = true;
    try {
      const pid = project(), epoch = projectEpoch;
      await captureDocCards(pid, doc.candidateCards, doc.rid);
      if (epoch !== projectEpoch) return;
      doc.imported = true;
      if (boundToProject(form) && doc === planDraft.doc) $('planSummary').innerHTML = planSummary();
      // Refresh the knowledge snapshot without rebuilding the engineer's in-progress form.
      await refresh(pid, true);
      if (boundToProject(form)) $('flowNotes').innerHTML = flowNotes(getSpec().notes);
      if (epoch === projectEpoch) toast(pmic ? '已存入本项目「目标与规格」待核，未派工。' : '已存为本项目待核卡，未派工。');
    } finally {
      doc.saving = false;
    }
  }
  async function draftPlan(f) {
    if (!boundToProject(f)) return tell(projectHint);
    if ($('preview').disabled || $('directDispatch')?.disabled)
      return toast(pmic ? '请等工作包预览或派工结束后再整理方案。' : '请等工作包预览结束后再整理方案。');
    const epoch = projectEpoch, button = $('draftPlanBtn'), ideaBox = $('roughIdea'), tweakBox = $('planTweak');
    const { flow, task, accept, researcher, workers, taskTier, subtasks, basis, include, includeRevs, exclude, notes,
      sourceArchRev, sourceBlockId, sourceVerdict, sourceDrill } = getSpec();
    const sources = pmic ? { sourceArchRev, sourceBlockId, sourceVerdict, sourceDrill } : {};
    const hasCurrent = task.trim() || subtasks?.length || (pmic && (accept.trim() || flow === 'distill'));
    const planInclude = pmic ? include.slice(0, 64) : include;
    const idea = ideaBox.value.trim() || short(task.trim(), 4000, 4000, ''), tweak = tweakBox.value.trim();
    if (!idea) {
      ideaBox.focus();
      return toast('请先说说大概想法，或在下方填写需要修补的任务。');
    }
    const current = () => epoch === projectEpoch && boundToProject(f);
    let edited = false;
    const markEdited = () => { edited = true; };
    f.addEventListener('input', markEdited);
    button.disabled = true;
    button.textContent = '正在结合项目目标与现行知识整理细节方案…';
    try {
      const { plan, rationale, warning, source, engine } = await post({
        action: 'planTask', projectId: project(), idea, ...sources,
        ...(pmic && flow !== 'distill' ? { maturityStage: maturityOf({ flow, maturityStage: f.elements.maturityStage?.value }) } : {}),
        ...(tweak ? { tweak } : {}),
        ...(basis ? { basis } : {}),
        ...(planInclude.length ? { include: planInclude } : {}),
        ...(includeRevs ? { includeRevs: Object.fromEntries(
          Object.entries(includeRevs).filter(([id]) => planInclude.includes(id))) } : {}),
        ...(exclude.length ? { exclude: pmic ? exclude.slice(0, 64) : exclude } : {}),
        ...(pmic && notes?.length ? { notes: notes.slice(0, 64) } : {}),
        ...(hasCurrent ? { current: { flow, task, accept, researcher, workers, ...sources,
          ...(subtasks?.length ? { taskTier, subtasks } : {}) } } : {}),
      });
      if (!current()) return;
      if (edited) return toast('整理期间已修改输入，已保留你的修改。请按新内容重新整理。');
      if (typeof plan?.task !== 'string' || !plan.task.trim() || !Object.hasOwn(flows, plan.flow) ||
          ![plan.tags, plan.workers, plan.include].every((v) => v == null || Array.isArray(v)))
        throw Error('方案信息不完整，请重新整理或直接填写。');
      if (pmic && plan.flow === 'design' && plan.subtasks != null &&
          (!Array.isArray(plan.subtasks) || plan.subtasks.length > 6 || plan.subtasks.some((s) =>
            !roleIds.includes(s?.worker) || typeof s.title !== 'string' || typeof s.goal !== 'string')))
        throw Error('并行方案信息不完整或超过 6 项，请重新整理或直接填写。');
      const fields = f.elements;
      if (plan.basis && ![...fields.basis.options].some((o) => o.value === plan.basis))
        throw Error('方案引用的工程材料已变化，请刷新后重新选择依据。');
      const plannedSubtasks = pmic && plan.flow === 'design' && !!plan.subtasks?.length;
      if (plannedSubtasks || (pmic && $('pmicSubtaskList') && Array.isArray(plan.workers))) {
        if (f._subtasksEdited) snapshotRdAssignment(f);
        replaceRdAssignment(f, plannedSubtasks ? plan : { workers: plan.workers }, '', !!f._prevRdAssignment);
        f._subtasksEdited = plannedSubtasks;
      } else if (!pmic || plan.flow === 'design') {
        for (const box of f.querySelectorAll('[name=workers]')) box.checked = (plan.workers || []).includes(box.value);
      }
      fields.flow.value = plan.flow;
      fields.task.value = plan.task;
      fields.accept.value = plan.accept || '';
      if (plan.researcher || researcher) fields.researcher.value = plan.researcher || researcher;
      fields.tags.value = (plan.tags || []).join('，');
      for (const policy of f.querySelectorAll('[data-policy]')) {
        if (policy.value === 'exclude' || (pmic && cardLibrary(card(policy.dataset.policy)) === 'personal')) continue;
        if ((plan.include || []).includes(policy.dataset.policy)) {
          policy.value = 'include';
          policy.closest('details').open = true;
        } else if (policy.value === 'include') policy.value = 'auto';
      }
      if (plan.basis != null) fields.basis.value = plan.basis;
      if (pmic && plan.deliveryTarget) planDraft.aiSuggestedTarget = plan.deliveryTarget;
      updateDeliveryTarget(f, plan.deliveryTarget);
      planDraft.result = { rationale, warning, source, engine };
      if (pmic) {
        delete planDraft.directDispatchTicket;
        planDraft.syncedIdea = ideaBox.value.trim();
        planDraft.syncedTweak = tweak;
        if (fields.tags.value || plan.include?.length) $('pmicAdvancedPackage').open = true;
      }
      $('planSummary').innerHTML = planSummary();
      flowDirty = true;
      f.autoFitFormBudget();
      rememberTask();
    } catch (e) {
      if (current()) tell(e.name === 'TimeoutError' ? '整理超时，输入已保留。可重试或直接修补方案。' : e.message);
    } finally {
      f.removeEventListener('input', markEdited);
      if (f.isConnected) {
        button.disabled = false;
        button.textContent = planButtonLabel(f.elements.task.value);
      }
    }
  }
  function packageWorkers(d) {
    if (d.flow === 'distill') return ['knowledge'];
    return [d.researcher, ...d.workers, 'tech_challenge', ...(d.deliveryTarget === 'analysis' ? [] : ['knowledge'])];
  }
  function updatePackageSummary(d = getSpec()) {
    const summary = $('workPackageSummary');
    if (!summary) return;
    const included = new Set(d.include);
    const personal = d.personalIncludeRevs ? state.cards.filter((c) => c.state === 'active' && !c.stale &&
      included.has(c.id) && d.personalIncludeRevs.get(c.id) === String(c.rev)).length : Object.keys(d.includeRevs || {}).length;
    const projectCards = state.cards.filter((c) => cardLibrary(c) === 'project' && c.state === 'active' && !c.stale &&
      (fixedBasis(c) || included.has(c.id))).length;
    const items = [packageWorkers(d).length + ' 岗', targetName(d), '项目卡 ' + projectCards, '本人卡 ' + personal,
      d.basis ? '附图纸 1 份' : '未附图纸', '授权目录 ' + (d.systemRoots?.length || 0)];
    const stage = maturityStages[maturityOf(d)];
    if (stage) items.splice(2, 0, stage[0] + ' · ' + stage[2]);
    summary.title = leanPmicTier(d) ? '项目卡计数含规格索引。各岗带入的全文以预览为准。' :
      '项目卡含常驻和手动指定的现行依据。按相关性检索的结果以预览为准。';
    summary.innerHTML = items.map((item) => `<span>${h(item)}</span>`).join('');
  }
  function initFlow() {
    if (projectReadOnly()) return;
    const f = $('flowForm');
    bindProject(f);
    if (pmic) {
      f._activeTierPreset = planDraft.activeTierPreset || '';
      f._subtasksEdited = !!planDraft.subtasksEdited;
      f._prevRdAssignment = planDraft.prevRdAssignment;
      const markFlowEdit = (e) => {
        delete planDraft.directDispatchTicket;
        if (e.target.matches('[data-subtask-title], [data-subtask-goal], [data-subtask-worker], [data-subtask-wave]')) f._subtasksEdited = true;
      };
      f.addEventListener('input', markFlowEdit);
      f.addEventListener('change', markFlowEdit);
    }
    const { task, accept } = f.elements;
    const planButton = $('draftPlanBtn');
    planButton.textContent = planButtonLabel(task.value);
    $('planTweak').onkeydown = (e) => {
      if (e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        planButton.click();
      }
    };
    const updateTask = countField(task, false), updateAccept = countField(accept, false);
    const budgetLabel = $('pmicAdvancedPackage')?.querySelector('summary');
    const budgetNotice = $('pmicAdvancedPackage')?.querySelector(':scope > .notice-text');
    const systemNotice = budgetNotice?.textContent;
    let indexedSpecs = false;
    function updateBudgetLabel(d = getSpec()) {
      if (!budgetLabel) return;
      const lean = leanPmicTier(d);
      const basis = isArchRouteEval(d) ? '路线相关规格全文 + 其余规格索引按需调阅' :
        lean ? '本模块规格全文 + 其余规格索引按需调阅' : '规格与硬边界自动常驻';
      budgetLabel.textContent = `高级工作包与只读目录设置（每岗预算 ${f.elements.budget.value} 字 · ${basis}）`;
      if (indexedSpecs !== lean) {
        indexedSpecs = lean;
        budgetNotice.textContent = lean ?
          '项目目标、全局硬边界和项目固定卡自动带入。现行规格按模块带入全文或索引。派工前请核对本人卡和目录授权。' : systemNotice;
        for (const badge of f.querySelectorAll('[data-tier-spec]')) badge.textContent = lean ? '按模块带入' : '常驻必带';
      }
    }
    function draw(d) {
      const dis = d.flow === 'distill',
        design = d.flow === 'design';
      if ($('linkedDemand')) $('linkedDemand').hidden = !d.demandId;
      task.maxLength = d.demandId ? 12000 : 4000;
      accept.maxLength = d.demandId ? 2000 : 1500;
      updateTask();
      updateAccept();
      $('researchRow').hidden = dis;
      if (pmic) {
        $('deliveryTargetRow').hidden = dis;
        $('maturityStageRow').hidden = dis;
      }
      $('materialRow').hidden = dis;
      $('systemRead').hidden = dis;
      if ($('skillPolicies')) $('skillPolicies').hidden = dis;
      if (dis && !pmic) f.elements.authorizeSystem.checked = false;
      $('directoryFields').hidden = dis || !f.elements.authorizeSystem.checked;
      f.elements.systemRoots.disabled = $('directoryFields').hidden;
      f.elements.systemRoots.required = !$('directoryFields').hidden;
      $('rdRow').hidden = !design;
      if (pmic) for (const input of f.querySelectorAll('#pmicSubtaskList input')) input.disabled = !design;
      const analysis = pmic && d.deliveryTarget === 'analysis' && !dis;
      const rows = packageWorkers(d);
      if (pmic) updatePackageSummary(d);
      $('graphPreview').innerHTML = graph(
        rows.map((worker, i) => pmic && d.subtasks?.[i - 1]
          ? { worker, phase: 'work', subtask: d.subtasks[i - 1].title, wave: d.subtasks[i - 1].wave } : { worker }),
        true,
        { deliveryTarget: d.deliveryTarget, flow: d.flow },
      );
      const allSecond = pmic && design && d.subtasks?.length &&
        [...f.querySelectorAll('[data-subtask-wave]')].filter((el) => el.value === '2').length === d.subtasks.length;
      $('sequenceInfo').textContent = rows.length + (analysis ? ' 岗 · 省去自动建卡汇总' : ' 岗 · 每岗每轮至多 6 步') +
        (allSecond ? ' · 未设第 1 梯队，本轮按单梯队并行' : '');
      for (const box of f.querySelectorAll('[name=workers]'))
        box.disabled = !box.checked && d.workers.length >= (pmic ? 6 : 3);
      if (dis) {
        $('flowNotes').open = true;
        if (pmic) $('pmicAdvancedPackage').open = true;
      }
    }
    f.autoFitFormBudget = () => {
      const d = getSpec();
      draw(d);
      if (!planDraft.budgetCustom) {
        const next = recommendedTaskBudget(d, d.budget || DEFAULT_CONTEXT_BUDGET);
        if (leanPmicTier(d) || next > (d.budget || 0)) f.elements.budget.value = String(next);
      }
      updateBudgetLabel(d);
    };
    if (pmic && f.elements.taskTier) f.autoFitFormBudget();
    else draw(getSpec());
    initDocUpload(f, (res) => {
      planDraft.doc = { ...res, rid: uid(), imported: false, saving: false };
      flowDirty = true;
      if ((task.value.trim() || accept.value.trim()) &&
          !confirm('当前方案已有填写内容，是否用新上传文档整理的方案替换？')) {
        $('planSummary').innerHTML = planSummary();
        return;
      }
      const idea = $('roughIdea');
      if (!idea.value.trim()) fillDocField(idea, res.summary || `核对《${res.fileName}》中的 ${res.metrics?.length || 0} 项指标、${res.deliverables?.length || 0} 项交付需求与 ${res.constraints?.length || 0} 项约束。`);
      if (Object.hasOwn(flows, res.suggestedFlow)) f.elements.flow.value = res.suggestedFlow;
      if (res.taskDraft) fillDocField(task, res.taskDraft);
      if (res.acceptDraft) fillDocField(accept, res.acceptDraft);
      if (res.suggestedTags?.length) fillDocField(f.elements.tags,
        Array.isArray(res.suggestedTags) ? res.suggestedTags.join('，') : res.suggestedTags);
      updateDeliveryTarget(f);
      planDraft.result = null;
      $('planSummary').innerHTML = planSummary();
      f.autoFitFormBudget();
      rememberTask();
    });
    f.onchange = (e) => {
      if (pmic && boundToProject(f)) {
        if (e.target.name === 'deliveryTarget') {
          planDraft.targetCustom = true;
          planDraft.deliveryTarget = e.target.value;
        } else if (e.target.name === 'workers' || e.target.name === 'flow') updateDeliveryTarget(f);
        else if (e.target.matches('[data-subtask-worker]'))
          f.querySelector('[data-task-tier-label]').innerHTML = tag(taskTierLabel(getSpec()), 'info');
      }
      f.autoFitFormBudget();
    };
    f.oninput = (e) => {
      if (!boundToProject(f)) return;
      if (pmic && e.target.hasAttribute('data-subtask-title')) draw(getSpec());
      if (pmic && (e.target === task || e.target.id === 'roughIdea')) {
        const previous = f.elements.deliveryTarget.value;
        updateDeliveryTarget(f);
        if (previous !== f.elements.deliveryTarget.value) draw(getSpec());
        else updatePackageSummary();
      } else if (pmic && e.target.name === 'systemRoots') updatePackageSummary();
      if (e.target.id === 'budget') {
        planDraft.budgetCustom = true;
        updateBudgetLabel();
      }
      if (e.target.id === 'roughIdea' || e.target.id === 'planTweak') {
        planDraft.idea = $('roughIdea').value;
        planDraft.tweak = $('planTweak').value;
        return;
      }
      if (e.target === task && !planButton.disabled) planButton.textContent = planButtonLabel(task.value);
      flowDirty = true;
    };
    // Native validation runs on submit, or via reportValidity for the direct action.
    if (pmic) f.addEventListener('invalid', (e) => {
      if ($('pmicAdvancedPackage').contains(e.target)) $('pmicAdvancedPackage').open = true;
      if (e.target.matches('[data-subtask-title], [data-subtask-goal]') && e.target.validity.valueMissing)
        toast('请填写每个并行执行岗的子任务名称和具体目标。');
    }, true);
    function prepareFlowSpec(direct) {
      if (!boundToProject(f)) return tell(projectHint);
      if ($('preview').disabled || $('directDispatch')?.disabled) return;
      if (planButton.disabled) return toast(direct ? '请等方案整理完成后再派工。' : '请等方案整理完成后再预览。');
      if (direct && !f.reportValidity()) return;
      if (pmic) {
        const idea = $('roughIdea').value.trim(), tweak = $('planTweak').value.trim();
        const text = task.value.trim();
        const extra = [
          idea && (!text || (idea !== planDraft.syncedIdea && !text.includes(idea))) && idea,
          tweak && (!text || (tweak !== planDraft.syncedTweak && !text.includes(tweak))) && '补充要求：' + tweak,
        ].filter(Boolean).join('\n');
        if (!text && !extra) {
          task.focus();
          return toast('请填写设计任务或下方任务说明。');
        }
        const merge = extra && (direct || !text ||
          confirm('顶部「设计任务 / 补充修补意见」有尚未合并到下方任务说明的内容，是否自动追加到本次任务后再预览？'));
        if (merge) {
          const merged = text ? text + '\n' + extra : extra;
          if (merged.length > task.maxLength)
            return toast('合并后任务说明超过 ' + task.maxLength + ' 字，请精简后再' + (direct ? '派工' : '预览') + '。已保留原文。');
          task.value = merged;
          task.dispatchEvent(new Event('input', { bubbles: true }));
          updateTask();
        }
        if (!extra || merge) {
          planDraft.syncedIdea = idea;
          planDraft.syncedTweak = tweak;
        }
      }
      // Setting .value or changing maxlength never guarantees a native tooLong error.
      const over = updateTask() ? task : updateAccept() ? accept : null;
      if (over) {
        over.focus();
        over.scrollIntoView({ block: 'center' });
        return toast(over.nextElementSibling.textContent);
      }
      if (!planDraft.budgetCustom) f.autoFitFormBudget?.();
      const spec = { ...getSpec(), projectId: project() };
      if (spec.systemRoots && (!spec.systemRoots.length || spec.systemRoots.length > 4))
        return toast('请填写 1～4 个本机工程目录，每行一个。');
      if (spec.flow === 'design' && !spec.workers.length) return toast('请选择至少一个研发岗位。');
      if (spec.subtasks?.length) {
        const seen = new Set();
        for (const [i, { worker, title, goal }] of spec.subtasks.entries()) {
          const pair = worker + '|' + title;
          const badTitle = !title || title.length > 80 || seen.has(pair);
          if (badTitle || !goal || goal.length > 600) {
            const row = f.querySelector(`[data-subtask-row="${i}"]`);
            row.querySelector(badTitle ? '[data-subtask-title]' : '[data-subtask-goal]').focus();
            return toast(`并行执行岗 ${i + 1}：` + (seen.has(pair) ? '同一岗位的子任务或方案名不能重复。' :
              badTitle ? '请填写 1～80 字的子任务或方案名。' : '请填写 1～600 字的具体目标。'));
          }
          seen.add(pair);
        }
      }
      if (spec.preloadSkills?.length > 8 || spec.excludeSkills?.length > 64)
        return toast('请调整本轮技能策略，最多预载 8 项、排除 64 项。');
      return spec;
    }
    f.onsubmit = (e) => {
      e.preventDefault();
      return submitFlow(false);
    };
    if (pmic) f.submitDirectFlow = () => submitFlow(true);
    async function submitFlow(direct) {
      const spec = prepareFlowSpec(direct);
      if (!spec) return;
      const preview = $('preview'), dispatch = $('directDispatch');
      preview.disabled = true;
      if (dispatch) dispatch.disabled = true;
      const original = preview.textContent;
      const current = guardUI(true);
      // The two plan inputs aren't part of getSpec() after merging.
      const idea = $('roughIdea').value, tweak = $('planTweak').value;
      if (spec.systemRoots) preview.textContent = '正在核对目录与可读文件…';
      try {
        const data = await post({ action: 'preview', spec });
        if (current() && boundToProject(f) && project() === spec.projectId) {
          if ((pmic && (idea !== $('roughIdea').value || tweak !== $('planTweak').value)) ||
              JSON.stringify({ ...getSpec(), projectId: project() }) !== JSON.stringify(spec))
            return toast('预览期间已修改输入，请按新内容重新预览。');
          if ($('panel').open) return;
          if (!direct || data.blockers?.length || !data.enabled || !data.steps?.length || spec.systemRoots?.length || data.confirmRequired)
            return confirmPreview(data, spec);
          // A lost dispatch receipt can be retried only for this exact preview.
          const key = JSON.stringify({ project: project(), spec, digest: data.digest });
          if (planDraft.directDispatchTicket?.key !== key) planDraft.directDispatchTicket = { key, rid: uid() };
          f.inert = true;
          await dispatchFlow(spec, data.digest, planDraft.directDispatchTicket.rid, f);
        }
      } catch (e) {
        tell(e.message);
      } finally {
        if (f.isConnected) {
          const dispatched = f.dataset.dispatched === '1';
          preview.disabled = dispatched;
          preview.textContent = original;
          if (dispatch) dispatch.disabled = dispatched;
          if (direct) f.inert = dispatched;
        }
      }
    }
  }
  async function dispatchFlow(spec, digest, requestId, directForm) {
    const result = await post({ action: 'dispatch', spec, digest, requestId, confirmed: true });
    if (directForm) {
      directForm.dataset.dispatched = '1';
      if (planDraft.directDispatchTicket?.rid === requestId) delete planDraft.directDispatchTicket;
      if (!boundToProject(directForm)) return;
    } else close();
    flowDirty = false;
    taskDraft = null;
    planDraft = {};
    if (pmic) {
      page = 'flow';
      flowView = 'run';
      selectedRunId = result.id;
    } else page = 'runs';
    if (!(await refresh(project(), true))) return;
    toast('本轮已受理，按实际回执显示进度。');
    if (!pmic) await openRun(result.id);
  }
  function confirmPreview(data, spec) {
    const systemRoots = data.systemRoots || [], blockers = data.blockers || [];
    const warnings = data.warnings || [], steps = data.steps || [];
    const waves = pmic && workWaves(steps);
    const badges = (names, label, css) => names?.length ?
      `<div class="hgroup skill-badges">${names.map((name) => tag(label + ' · ' + name, css)).join('')}</div>` : '';
    const sections = steps
      .map((s, i) => {
        const w = role(s.worker);
        return `<details ${i === 0 ? 'open' : ''} class="task-block" data-preview-worker="${h(s.worker)}"><summary>${i + 1}. ${waves ? waveBadge(s, waves) : ''}${h(w.name + ' · ' + w.role)}${pmic && s.subtask ? ' · ' + h(s.subtask) : ''}　${s.used} / ${s.budget} 字　·　带入 ${s.selected.length} 条　·　略过 ${s.omitted.length} 条
   <span class="model-label" data-channel="${h(s.resolvedModel.provider)}">${h(s.modelLabel)}</span></summary>
   ${pmic ? badges(s.preloadedSkills, '已预载', 'ok') + badges(s.availableSkills, '可调用', 'info') : ''}
   <div class="meter"><i style="width:${Math.min(100, (s.used * 100) / s.budget)}%"></i></div>${clamp(s.goal, 'preview:' + data.digest + ':' + i, 4, 'p')}
   <div class="summaries">${s.selected.map((c) => `<div class="row tight">${sourceBadge(c)}${pmic ? previewPdkBadge(c) : ''}<span>${h((card(c.id)?.code || '知识') + ' R' + c.rev + ' · ' + c.title)}</span><span class="mint">${h(c.why)}</span></div>`).join('')}</div>
   ${s.text ? `<details><summary>查看实际知识包和指纹</summary><pre class="word">${h(s.text)}</pre><div class="mono">${h(s.digest)}</div></details>` : ''}
   <details><summary>为什么没带入 · ${s.omitted.length}</summary><div class="sourceList">${s.omitted.map((c) => `<div class="lineage">${sourceBadge(c)}${h((card(c.id)?.code || '知识') + ' · ' + short(c.title, 95))}<div class="muted">${h(c.reason)}</div></div>`).join('')}</div></details></details>`;
      })
      .join('');
    const blocked = blockers.length > 0 || !data.enabled;
    const required = Number(data.requiredBudget) || Math.max(0, ...blockers.map((t) =>
      Number(String(t).match(/共需(?:至少)?\s*(\d+)\s*字/)?.[1] || 0)));
    let budgetFix = '';
    if (required > spec.budget && required <= MAX_CONTEXT_BUDGET && $('flowForm')) {
      const raised = Math.min(MAX_CONTEXT_BUDGET, Math.max(required, Math.ceil((required + 1200) / 500) * 500));
      budgetFix = `<div class="row preview-budget-fix">${btn('raiseBudgetPreview', '一键将每岗预算上调至 ' + raised + ' 字并重新预览', String(raised), 'primary mini')}</div>`;
    }
    const notices = blockers.map((t) => note(t, true)).join('') + budgetFix + warnings.map((t) => note(t, true)).join('');
    const title = '工作包预览 · ' + flows[data.flow || spec.flow];
    if (!steps.length) return modal(title, notices || note('未收到岗位工作包，请检查模型配置后重新预览。', true));
    if (pmic && spec.systemRoots?.length && spec.systemRoots.length !== systemRoots.length)
      return modal(title, notices + note('只读目录预览不完整，请重新预览并核对目录范围。', true));
    const architecture = pmic && spec.deliveryTarget === 'architecture';
    const analysis = pmic && spec.deliveryTarget === 'analysis';
    const targetTag = pmic ? tag(analysis ? '产出归宿：专项分析 · 不自动建卡' : architecture ?
      '产出归宿：项目架构（系统总账 + 模块任务书拓扑）' : '产出归宿：小型知识卡片 → 知识库', 'ok') : '';
    const deliveryNote = analysis ? '仅交付报告，不自动建卡。' : architecture ? '交付存入「项目架构」，请核对待验证项。' : '交付只收录为待核稿。';
    const stage = pmic && maturityStages[maturityOf(spec)];
    const body = `<div class="row"><strong>${h(data.project)} · 目标 R${data.goalRev}</strong>${tag('知识快照 R' + data.version, 'info')}${targetTag}${pmic && data.taskTier ? tag(taskTierLabel({ ...spec, taskTier: data.taskTier }), 'info') : ''}</div>
 ${stage ? `<div class="hgroup">${tag(stage[0] + ' · ' + stage[2], 'info')}<small>${h(stage[1])}</small></div>` : ''}
 ${clamp(data.task, 'preview:' + data.digest, 5, 'p')}
 ${note('使用 ' + data.model + '。共 ' + data.count + ' 岗，每岗每轮至多 6 步，查库与读文件合计至多 4 次，' +
    (pmic && spec.maturityStage === 'm1' ? '本轮不中途提问。' : '提问至多 2 次。') +
    '含一次自动返工及复核，上限 ' + data.maxCalls + ' 次模型调用。主动追问、退回和重试另计。')}
 ${systemRoots.length ? `<section class="grant-preview"><b>本轮只读授权 · ${systemRoots.length} 个目录</b>
   ${systemRoots.map((g) => `<div class="grant-line">${tag(g.alias, 'warn')}<code>${h(g.path)}</code><span>${g.limited ? '至少 ' : ''}${g.count} 个候选工程文件</span></div>`).join('')}
   <small>仅统计元数据，搜索和精读时另行拦截二进制文件与疑似凭据。</small></section>` : ''}
 ${steps.some((s) => s.resolvedModel.provider === 'gemini')
   ? note('包含 Gemini 岗位。其工作包、必要前置成果与按需查阅的资料会发送到 Google Interactions API。', true) : ''}
 ${notices}
 ${sections}
 ${blocked ? note(data.enabled ? '请按提示调整范围、预算或模型设置后重新预览。' : '当前模型不可用，仍可查看上下文。', true) :
   pmic ? note('确认无误后点击「确认派工」即可启动。' + deliveryNote + (systemRoots.length ? ' 本轮已开放上述本地目录只读权限。' : '')) :
   check('allow', '已核对岗位模型、调用额度和资料范围' + (systemRoots.length ? '，同意本轮只读上述目录并按需将片段提交给所列模型' : '') + '，确认派发。' + deliveryNote)}`;
    const rid = uid();
    const fm = modal(
      title,
      body,
      blocked ? '' : '确认派工',
      pmic && blocked ? null : async (fd) => {
        if (!pmic && !fd.has('allow')) throw Error('请确认材料与额度。');
        await dispatchFlow(spec, data.digest, rid);
      },
      true,
    );
    if (!pmic && !blocked) {
      $('confirmAction').disabled = true;
      fm.elements.allow.onchange = () => {
        $('confirmAction').disabled = !fm.elements.allow.checked;
      };
    }
  }
  function targetName(r) {
    return r.deliveryTarget === 'analysis' ? '专项分析' : r.deliveryTarget === 'architecture' ? '架构' : '知识卡';
  }
  function flowRail() {
    const groups = { '进行中': [], '待你裁决': [], '历史作业': [] };
    for (const r of state.runs) {
      const live = r.steps.some((s) => ['running', 'queued'].includes(s.state)) ||
        (!r.stale && !r.summaryPaused && ['running', 'queued', 'waiting'].includes(r.state));
      const pending = !live && (r.steps.some((s) => s.state === 'asking') ||
        (!r.stale && (r.summaryPaused || r.decisionDesk?.needsDecision || ['asking', 'review'].includes(r.state))));
      groups[r.dismissed ? '历史作业' : live ? '进行中' : pending ? '待你裁决' : '历史作业'].push(r);
    }
    const compose = btn('flowCompose', '＋ 新建 AI 作业', '', 'secondary',
      flowView === 'compose' ? 'aria-current="page"' : '');
    const row = (r) => `<button type="button" data-do="selectFlowRun" data-key="${h(r.id)}"
       title="${h(r.conclusionBrief || milestoneTitle(r))}" ${flowView === 'run' && selectedRunId === r.id ? 'aria-current="page"' : ''}>
       <span class="flow-run-label">${h(milestoneTitle(r))}</span>
       <span class="flow-run-meta">${r.flow !== 'distill' ? tag(maturityOf(r).toUpperCase(), 'info') : ''}
       ${r.summaryPaused ? tag('汇总暂停', 'warn') : status(r.stale ? 'stale' : r.state)}
       ${!r.dismissed && r.decisionDesk?.needsDecision ? (r.decisionDesk.stance === 'release' ? tag('建议放行', 'ok') :
         r.decisionDesk.stance === 'return' ? tag('建议打回', 'warn') : '') : ''}
       ${tag(targetName(r), 'info')}<small>${h(r.done)} / ${r.steps.length} 步</small></span></button>`;
    return `<div class="flow-count">AI 作业 · 共 ${state.runs.length} 轮</div>` + compose + skillLibraryButton('🧩 模型技能库', 'ghost') + (state.runs.length ? Object.entries(groups).filter(([, list]) => list.length)
      .map(([label, list]) => `<section><h3>${label} · ${list.length}</h3>${list.map(row).join('')}</section>`).join('')
      : '<p class="muted">暂无作业记录</p>');
  }
  function flowWorkspace() {
    if (flowView === 'run' && !run(selectedRunId)) selectedRunId = state.runs[0]?.id || '';
    const canvas = flowView === 'compose' ? flowPage() :
      `<article id="flowReader" data-runid="${h(selectedRunId)}" tabindex="-1" aria-label="作业详情与交付">
        ${selectedRunId ? '<p role="status">正在读取作业…</p>' : empty('尚未派工', '新建 AI 作业后，可预览工作包或直接派工。')}
      </article>`;
    return `<div class="pmic-flow-workspace">
      <nav class="flow-rail" aria-label="项目 AI 作业"></nav>
      <section id="flowMainCanvas" aria-label="AI 作业">${canvas}</section></div>`;
  }
  function runPage() {
    return (
      heading(
        '工作记录',
        '沿版本和依赖查看每一步的输入、成果和未决项。',
        btn('newFlow', pmic ? '＋ 发起 AI 设计 / 复核' : '＋ 新一轮工作', '', 'primary'),
      ) +
      `<div class="grid"><div class="stack">${state.runs.length ? state.runs.map(runTile).join('') : empty('尚未派工', '先预览上下文，明确确认后才执行。')}</div><div class="stack">${goalPanel()}${attention()}${team.history(state.collab)}</div></div>`
    );
  }
  function runForAction(id) {
    const listed = run(id);
    // A retried step can finish between the state snapshot and the reader request.
    const detail = pmic && page === 'flow' && flowView === 'run' && $('flowReader')?.displayedRun;
    if (detail?.id !== id || !listed || listed.steps?.some((s, i) => s.rev > detail.steps[i]?.rev)) return listed;
    return detail;
  }
  async function dismissRun(runId) {
    const r = runForAction(runId);
    if (!r || r.dismissed) return;
    if (r.steps?.some((s) => ['running', 'queued', 'asking'].includes(s.state)) &&
        !confirm('当前轮次仍有步骤在执行或等待答复，确认终止并移出待办？')) return;
    await mutation({ action: 'dismissRun', runId });
    await refresh(project(), true);
    toast('已关闭该条待办，历史记录仍可在作业列表中查阅。');
  }
  function refreshRetryButton(s, r, label) {
    return btn('refreshRetryStep', label, s.id, 'mini primary',
      'data-rev="' + h(s.rev) + '" data-run="' + h(r.id) + '"');
  }
  function refreshRetryStep(stepId, rev, runId) {
    return subModal(stepId + ' · 按最新依据重试',
      note('将自动对齐当前最新的项目目标、现行规格与知识快照，保留前序已完成步骤成果并重新排队执行本步（消耗本步模型额度）。', true),
      '确认重试', async (fd, f) => {
        await mutation({ action: 'refreshAndRetryStep', id: stepId, rev: Number(rev), confirmed: true }, (f.dataset.rid ||= uid()));
        close();
        await refresh(project(), true);
        if (runId && page === 'flow' && flowView === 'run' && selectedRunId === runId) await refreshRunReader(runId);
        toast('已对齐最新依据并重新排队执行。');
      });
  }
  function resume(id) {
    const r = runForAction(id);
    if (!r) return;
    const input = defaultTask(r.flow);
    if (pmic && r.flow !== 'distill') input.maturityStage = maturityOf(r);
    if (pmic && (['failed', 'blocked', 'stopped'].includes(r.state) || r.stale)) input.replacesRunId = r.id;
    input.task = r.task;
    input.basis = r.steps[0]?.coreBasis || '';
    input.accept = r.accept;
    input.researcher = r.flow === 'distill' ? 'research' : r.steps[0].worker;
    input.workers = r.steps.filter((t) => roleIds.includes(t.worker)).map((v) => v.worker);
    if (pmic && r.flow === 'design') {
      const designSteps = r.steps.slice(1, r.steps.length - (r.deliveryTarget === 'analysis' ? 1 : 2));
      if (designSteps.length && designSteps.every((t) => t.coreSubtask)) {
        input.taskTier = r.taskTier || (r.deliveryTarget === 'architecture' ? 'system' :
          designSteps.some(secondWave) ? 'module' : 'subblock_opt');
        input.subtasks = designSteps.map((t) => ({ worker: t.worker, title: t.coreSubtask, goal: t.goal,
          ...(input.taskTier !== 'subblock_opt' && secondWave(t) ? { wave: 2 } : {}) }));
      }
    }
    if (pmic) input.deliveryTarget = r.deliveryTarget || inferDeliveryTarget(input, '');
    Object.assign(input, reusableRunBasis(r, true));
    if (!startFlow(input)) return;
    if (pmic && input.subtasks?.length) {
      planDraft.subtasksEdited = true;
      if ($('flowForm')) $('flowForm')._subtasksEdited = true;
    }
    toast(pmic ? '已带入任务和可用依据。本人卡仅沿用同版，请核对后派工。' :
      '已带入任务和当前可用依据。旧版不自动沿用，请重新预览。');
  }
  const stepRawSteps = new Set();
  function hasStepMarkdown(text) {
    return /^(?:\s*#{1,4}\s+\S|\s*[-*+]\s+\S|\s*\d+[.)]\s+\S|\s*`{3,}|\s*>\s+\S|\s*\|.+\|\s*\r?\n\s*\|[\s:|-]+\|)|\*\*[^*\n]+\*\*/m.test(text);
  }
  function renderStepMarkdown(text) {
    return renderArchMarkdown(text, false, { step: true });
  }
  function pmicFriendlyStepError(text) {
    if (/模型步骤格式或授权范围无效。|模型未返回结构化步骤。/.test(text))
      return '模型返回格式异常（未按约定 JSON 结构收尾），可按最新依据重试。';
    if (/交付字段为空或过长/.test(text)) return '模型交付内容为空或超出长度上限，可重试本步。';
    return text;
  }
  function drillButton(r, stepId, blocker) {
    const attrs = `data-run="${h(r.id)}" data-step="${h(stepId)}"`;
    return blocker
      ? btn('drillSubblockOpt', '🏆 下钻 L3 竞标破局', '', 'ghost mini', `${attrs} data-blocker="${h(blocker.summary || '')}"`)
      : btn('drillSubblockOpt', '🏆 下钻 L3 多方案竞标', '', 'ghost', attrs);
  }
  function stepHtml(s, r, publishable, waves) {
    const w = role(s.worker),
      result = s.history.filter((x) => x.kind === 'result').at(-1),
      checks = result?.checks || [];
    const can = !!result && !r.stale;
    const refreshRetry = pmic && s.canRefreshRetry && !projectReadOnly();
    const canRetry = ['failed', 'stopped'].includes(s.state) && !r.stale && !refreshRetry;
    const delivered = can && ['approved', 'done'].includes(s.state);
    const finalStep = s === r.steps.at(-1);
    const staleResult = pmic && result && r.stale;
    const rescue = finalStep && r.stale && publishable;
    const finalReview = pmic && can && finalStep && s.state === 'review' && !s.summaryPaused;
    const evidence = result ? 'data-rev="' + h(result.version) + '" data-sha="' + h(s.resultHash) + '"' : '';
    const markdown = pmic && result && (hasStepMarkdown(result.text) || /^\s*~{3,}aw-cards\b/im.test(result.text));
    const raw = markdown && stepRawSteps.has(s.id);
    // HTML normalizes CRLF and consumes a leading newline immediately after a pre start tag.
    const original = pmic && result ? h(result.text).replace(/\r/g, '&#13;').replace(/^\n/, '\n\n') : '';
    const delivery = markdown ? `<div class="pmic-step-markdown word" ${raw ? 'hidden' : `data-result-step="${h(s.id)}"`} data-result-version="${h(result.version)}">${renderStepMarkdown(result.text)}</div>
      <pre class="word" ${raw ? `data-result-step="${h(s.id)}"` : `data-raw-step="${h(s.id)}"`} data-result-version="${h(result.version)}" ${raw ? '' : 'hidden'}>${original}</pre>` :
      pmic && result ? `<pre class="word" data-result-step="${h(s.id)}" data-result-version="${h(result.version)}">${original}</pre>` :
      result ? clamp(result.text, 'result:' + s.id + ':' + result.version, 6, 'pre', 'word') : '';
    let acts = [];
    if (['queued', 'waiting', 'running', 'asking', 'blocked'].includes(s.state)) acts.push(['stop', '停止此步']);
    if (canRetry) acts.push(['retry', '重试']);
    if (can && ['done', 'review'].includes(s.state)) {
      acts.push(['ask', '追问']);
      if (s.phase === 'work' || (!s.summaryPaused && ['summary', 'manual'].includes(s.phase)))
        acts.push(['return', '退回修改']);
      if (s.summaryPaused) acts.push(['continueSummary', '看风险稿']);
      if (['summary', 'manual'].includes(s.phase) && !s.open_findings && !s.mathPending && !(pmic && r.decisionDesk?.needsDecision))
        acts.push(['approve', '接收材料']);
    }
    const expanded = pmic ? ['asking', 'failed'].includes(s.state) :
      ['review', 'running', 'asking', 'failed'].includes(s.state) || finalStep;
    const total = s.calcTotal ?? checks.length, passed = s.calcPassed ?? checks.filter((c) => c.status === 'pass').length;
    const calc = pmic && (total || s.mathPending) ? (s.mathPending || passed !== total ? tag('算式需复核', 'issue') :
      tag(`算式 ${passed}/${total} 一致`, 'ok')) : '';
    const stepTitle = h(s.id) + '　' + h(w.name + ' · ' + w.role + (pmic && s.coreSubtask ? ' · ' + s.coreSubtask : ''));
    const version = result ? '· V' + h(result.version) : '';
    const summary = pmic ? `<span class="pmic-step-heading"><span>${waveBadge(s, waves)}${stepTitle} ${version}</span>
      <span>${calc}${status(s.state)}</span></span>${s.brief ? `<small class="pmic-step-brief">${h(s.brief)}</small>` : ''}` :
      `${stepTitle}　${h(labels[s.state])} ${version}`;
    const meta = `${s.resolvedModel ? `<div class="step-model"><span class="model-label" data-channel="${h(s.resolvedModel.provider)}">${h(pmic ? pmicModelText(modelLabel(s.resolvedModel)) : modelLabel(s.resolvedModel))}</span>
   ${s.engine && s.engine !== modelLabel(s.resolvedModel) ? h(s.engine) : ''} ${s.proof ? `<small>${totalUsage(s)}</small>` : ''}</div>` : ''}
 ${clamp(s.goal, 'step:' + s.id + ':goal', 4, 'p', 'muted wrap')}${s.live ? '<p class="mint">' + h(s.live) + '</p>' : ''}
 ${traceSteps(s)}
 ${s.coreDynamicRefs?.length ? `<div class="lineage">运行中绑定的依据　${s.coreDynamicRefs.map((v) => tag((card(v.id)?.code || '知识') + ' · r' + v.rev, 'info')).join(' ')}</div>` : ''}
 ${auditTable(s.sysReadAudit)}
 <details class="step-context"><summary>冻结的知识包 · ${s.coreRefs.length} 条引用　${[...s.context].length} 字</summary><pre class="word">${h(s.context)}</pre><div class="mono">${h(s.coreDigest)}</div></details>`;
    return `<details class="task-block" data-step="${h(s.id)}"${pmic && expanded ? ' data-default-expanded' : ''} ${expanded ? 'open' : ''}>
 <summary>${summary}</summary>
 ${choiceCard(s, r)}
 ${pmic ? '' : meta}
 ${delivery}
 ${pmic ? `<details class="pmic-step-meta"><summary>查看本步原始指令、检索轨迹与冻结知识包（${s.coreRefs.length} 条引用）</summary>${meta}</details>` : ''}
 ${checks.length ? `<details class="calc-summary"${s.mathPending ? ' data-default-expanded open' : ''}><summary>本机算术复算 · ${checks.length} 项 · 工程验证需另行核实</summary>
 ${checks.map((c) => `<div class="lineage">${tag(c.status === 'pass' ? '一致' : '需复核', c.status === 'pass' ? 'ok' : 'issue')} ${h(c.label)}<p class="wrap">${h(c.message)}${c.unit ? ' · ' + h(c.unit) : ''}</p></div>`).join('')}</details>` : ''}
 ${s.summaryPaused ? note('未决缺陷尚未修复，请退回对应执行岗或明确申请风险稿。', true) : ''}
 ${s.history
   .slice(-1)
   .filter((x) => x.kind === 'error')
   .map((x) => note(pmic ? pmicFriendlyStepError(x.text) : x.text, true))
   .join('')}
 ${rescue ? note('本轮基于旧版依据（目标 R' + r.goalRev +
    (r.reasons?.length ? ' · ' + r.reasons.join('；') : '') + '），可带入下一轮按最新依据复查，或先存入项目架构再局部刷新。', true) : ''}
 <div class="buttonbar">${acts.map(([op, label]) => btn('operate', label, s.id + '|' + op, 'mini', 'data-rev="' + h(s.rev) + '"')).join('')}
 ${isDrillableBranch(r, s) ? drillButton(r, s.id) : ''}${markdown ? btn('toggleStepRaw', raw ? '切换排版视图' : '查看原文', s.id, 'mini ghost') : ''}
 ${refreshRetry ? refreshRetryButton(s, r, '↻ 按最新依据重试本步') +
    (rescue ? '' : btn('resume', '带入下一轮（重设参数）', r.id, 'mini secondary')) : ''}${canRetry ? btn('resume', '带入下一轮（应用最新模型设置）', r.id, 'mini secondary') : ''}
 ${result ? btn('jobPage', '下载本步网页', s.id, 'mini ghost', evidence) : ''}
 ${rescue ? btn('resume', '↻ 带入下一轮按最新依据复查', r.id, 'mini primary') +
    btn('publishRunArch', '🏛 先存入项目架构（标为待按新版复查）', r.id, 'mini secondary') : ''}
 ${finalReview && publishable ? btn('publishRunArch', '🏛 存入项目架构（保留待验证风险）', r.id, 'mini secondary') : ''}
 ${(delivered && pmic) || staleResult || finalReview ? btn('distillJobCards', '✨ 提炼小型知识卡', s.id, 'mini secondary', evidence) : ''}
 ${delivered && pmic ? btn('jobSandbox', '转入图纸沙盒', s.id, 'mini secondary', evidence) + btn('jobReview', '提报审阅', s.id, 'mini', evidence) : ''}
 ${delivered && !pmic ? btn('jobSandbox', '存入本机跨模块沙盒', s.id, 'mini secondary', evidence) : ''}
 ${delivered && !pmic && finalStep ?
    btn('jobReview', '提报工程审阅', s.id, 'mini', evidence) +
    btn('collect', '整理为待核卡', s.id + '|' + result.version, 'mini') : ''}</div>
 <details class="step-history"><summary>意见与版本历史 · ${s.history.length}</summary>${s.history.map((x) => `<div class="lineage">${h(x.by)} · ${h(smallDate(x.at))} · ${h(x.kind === 'result' ? '交付 V' + x.version : { question: '追问', answer: '答复', choice_question: '员工提问', choice_answer: '工程师拍板', approve: '接收', feedback: '反馈', error: '异常', retry: '重试', invalidate: '依据失效' }[x.kind] || x.kind)}<p class="wrap">${h(x.text)}</p></div>`).join('')}</details>
 </details>`;
  }
  function pmicVerdict(r) {
    if (!pmic || r.taskTier !== 'subblock_opt' || r.stale || r.localOnly) return;
    const busy = (s) => ['queued', 'running', 'waiting', 'asking'].includes(s.state);
    if (busy(r) || r.steps.some(busy)) return;
    const latest = (step) => step?.history?.findLast((x) => x.kind === 'result');
    const check = r.steps.find((s) => s.phase === 'check'), result = latest(check);
    if (!['done', 'approved', 'review'].includes(check?.state) || !result?.text?.trim()) return;
    // A returned step keeps its old history. Never reduce a comparison to the surviving deliveries.
    const work = r.steps.filter((s) => s.phase === 'work');
    const candidates = work.filter((s) => !['research', 'feasibility'].includes(s.worker));
    if (!candidates.length || new Set(work.map((s) => s.id)).size !== work.length ||
        candidates.some((s) => !s.id || !s.coreSubtask?.trim() || !['approved', 'done'].includes(s.state) ||
          !latest(s)?.text?.trim())) return;
    if (check.deps && (check.deps.length !== work.length || work.some((s) => !check.deps.includes(s.id)))) return;
    const signature = JSON.stringify([check, ...candidates].map((s) =>
      [s.id, s.worker, s.coreSubtask, latest(s).version, s.resultHash]));
    const block = result.text.match(/^[ \t]*```aw-verdict[ \t]*\r?\n([\s\S]*?)^[ \t]*```[ \t]*\r?$/im);
    let data;
    try { if (block) data = JSON.parse(block[1]); } catch { /* Keep manual selection available. */ }
    const text = (v, max = 160) => typeof v === 'string' || typeof v === 'number' ? short(String(v).trim(), max, max, '') : '';
    const rows = (v) => Array.isArray(v) ? v.filter((row) => row && typeof row === 'object').slice(0, 128) : [];
    const winner = text(data?.winner), runnerUp = text(data?.runnerUp);
    const scheme = (v) => v.normalize('NFKC').replace(/\s+/g, '').toUpperCase().match(/^(?:方案|路线)?([A-Z])(?:[:、.（(\-]|$)/)?.[1];
    const unique = (matches) => matches.length === 1 ? matches[0] : undefined;
    const label = scheme(winner);
    const picked = winner && (candidates.find((s) => s.id === winner) ||
      unique(candidates.filter((s) => s.coreSubtask === winner)) ||
      (label && unique(candidates.filter((s) => scheme(s.coreSubtask) === label))));
    const parameters = rows(data?.parameters).map((p) => ({
      name: text(p.name), before: text(p.before, 1000), after: text(p.after, 1000), unit: text(p.unit, 64),
    })).filter((p) => p.name && p.after);
    const checks = rows(data?.checks).map((c) => ({
      name: text(c.name), status: 'unverified',
      detail: [text(c.target, 1000), text(c.method, 997)].filter(Boolean).join(' · ') || '待补验证目标与方法',
    })).filter((c) => c.name);
    const eliminated = rows(data?.eliminated).map((e) => ({
      scheme: text(e.scheme), reason: text(e.reason, 2000), scope: text(e.scope, 2000),
    })).filter((e) => e.scheme);
    return { winner, runnerUp, picked, summary: text(data?.summary, 2000), parameters, checks, eliminated,
      candidates, latest, check, result, signature };
  }
  function verdictCard(r) {
    const verdict = pmicVerdict(r);
    if (!verdict) return '';
    const { winner, runnerUp, picked, summary, parameters, eliminated, candidates, latest, signature } = verdict;
    const isArchEval = candidates.length > 0 && candidates.every((s) => s.worker === 'architect');
    return `<section class="panel strong stack compact" id="pmicVerdictCard">
      <div class="row"><h2>${isArchEval ? 'L1 架构路线比选裁决' : 'L3 多方案裁决'}</h2><div class="cardline">
        ${tag('胜出 · ' + (winner || '待选择'), picked ? 'ok' : 'warn')}${tag('次优 · ' + (runnerUp || '未指定'), 'info')}</div></div>
      <p class="wrap">${h(summary || '未提取到结构化裁决摘要，请核对独立复核交付后手动选择方案。')}</p>
      ${parameters.length ? `<div class="cardline">裁决参数差异 ${parameters.slice(0, 6).map((p) =>
        tag(short(p.name, 32) + '　' + short(p.before || '待核', 24) + ' → ' + short(p.after, 24) + ' ' + short(p.unit, 12))).join('')}
        ${parameters.length > 6 ? `等 ${parameters.length} 项` : ''}</div>` : ''}
      ${eliminated.length ? `<details><summary>淘汰方案 · ${eliminated.length}</summary><ul>${eliminated.map((e) =>
        `<li class="wrap"><b>${h(e.scheme)}</b>　${h(e.reason)}${e.scope ? '（' + h(e.scope) + '）' : ''}</li>`).join('')}</ul></details>` : ''}
      <label class="form-group" data-verdict-check="${h(signature)}">
        <span>${isArchEval ? '选定主架构路线 · 可改选其他候选路线，关键系统大账请独立复核' : '选定方案 · 可改选其他交付，裁决参数请独立复核'}</span><select data-verdict-scheme="${h(r.id)}">
          ${picked ? '' : '<option value="" selected>— 请人工选择方案 —</option>'}
          ${candidates.map((s) => `<option value="${h(s.id)}" data-rev="${h(latest(s).version)}" data-sha="${h(s.resultHash)}" ${s === picked ? 'selected' : ''}>${h(s.coreSubtask)}</option>`).join('')}
        </select></label>
      <div class="buttonbar">
        ${isArchEval ? btn('adoptWinnerToSystemArch', '🏛 按选定路线展开全芯片架构拆分', r.id, 'primary mini') : ''}
        ${btn('adoptVerdictSandbox', '✅ 采纳此方案 → 落验证沙盒', r.id, isArchEval ? 'secondary mini' : 'primary mini')}
        ${btn('continueWinnerRun', '🚀 仅带胜出方案深化下一轮', r.id, 'secondary mini')}
        ${eliminated.length ? btn('captureVerdictCounterexamples', '🛡 沉淀淘汰方案为反例卡', r.id, 'secondary mini') : ''}
      </div></section>`;
  }
  async function captureVerdictCounterexamples(r, verdict) {
    const pid = project(), epoch = projectEpoch;
    const refs = runBasisIds(r, null).slice(0, 8).map(card)
      .filter((c) => c?.state === 'active' && !c.stale && cardLibrary(c) === 'project')
      .map(({ id, rev }) => ({ id, rev }));
    let saved = 0;
    const sameProject = () => !stopped && epoch === projectEpoch && pid === project();
    try {
      for (const { scheme, reason, scope } of verdict.eliminated.slice(0, 5)) {
        if (!sameProject()) return;
        const key = [r.id, verdict.result.version, scheme].join('|');
        const request = verdictCaptures.get(key) || { rid: uid() };
        if (request.busy || request.saved) continue;
        request.busy = true;
        verdictCaptures.set(key, request);
        try {
          await mutation({ action: 'capture', kind: 'counterexample', library: 'project', state: 'draft', origin: 'worker',
            title: short('淘汰方案 · ' + scheme, 159, 159), body: scheme + '\n淘汰原因：' + (reason || '待核对复核交付'),
            scope, source: `${r.id} · ${verdict.check.id} V${verdict.result.version} · 多方案复核`, refs }, request.rid);
          request.saved = true;
          saved++;
        } finally {
          request.busy = false;
        }
      }
    } finally {
      if (saved && sameProject()) await refresh(pid, true);
    }
    if (sameProject()) toast(saved ? `已保存 ${saved} 张项目反例待核草稿。` : '本轮反例已保存或正在保存。');
  }
  function sandboxDomain(worker) {
    return { design: 'circuit', layout: 'layout', rd_floorplan: 'layout', rd_interconnect: 'layout',
      architect: 'architecture', rd_budget: 'architecture', rd_interface: 'verification' }[worker] ||
      (pmic ? 'circuit' : undefined);
  }
  function sandboxChecks(result, checks = []) {
    const verification = checks.slice();
    if (!verification.some((c) => c.name.trim() && !c.name.trim().startsWith('[算式复算]'))) {
      verification.unshift({ name: '验证边界', status: 'unverified',
        detail: '当前为理论推导与算式复核，待补充仿真或实测波形核对。' });
    }
    // Reserve room for the engineering checks even on a long calculation sheet.
    const calculations = (result.checks || []).slice(0, Math.max(0, 128 - verification.length)).map((c) => ({
      name: short('[算式复算] ' + (c.label || c.expression || '计算核对'), 159, 159),
      status: c.status === 'pass' ? 'passed' : 'failed',
      detail: short([c.message, c.unit].filter(Boolean).join(' · ') || '请核对计算记录', 1999, 1999),
    }));
    return [...calculations, ...verification].slice(0, 128);
  }
  async function verdictAction(action, id) {
    const select = $('pmicVerdictCard')?.querySelector('[data-verdict-scheme]');
    if (!pmic || select?.dataset.verdictScheme !== id) return;
    if (action !== 'captureVerdictCounterexamples' && !select.value) return tell('请先选择候选方案。');
    const current = guardUI(true), option = select.selectedOptions[0];
    const r = await get('run', { id });
    if (!current() || !select.isConnected || select.value !== option?.value) return;
    const verdict = pmicVerdict(r);
    if (r.id !== id || !verdict || select.closest('[data-verdict-check]').dataset.verdictCheck !== verdict.signature)
      return tell('裁决或依据已变化，请刷新后重新核对。');
    if (action === 'captureVerdictCounterexamples') return captureVerdictCounterexamples(r, verdict);
    const step = verdict.candidates.find((s) => s.id === option.value), result = verdict.latest(step);
    if (!result || Number(option.dataset.rev) !== result.version || option.dataset.sha !== step.resultHash)
      return tell('候选方案已变化，请重新核对交付。');
    const title = step.coreSubtask, excerpt = result.text.trim();
    const sourceVerdict = { runId: r.id, signature: verdict.signature };
    if (action === 'adoptWinnerToSystemArch') {
      if (!verdict.candidates.every((s) => s.worker === 'architect')) return tell('架构路线已变化，请刷新后重新核对。');
      const task = short(`按已拍板胜出架构路线「${title}」展开全芯片系统架构锁框、四本总账分解与片内个体模块任务书拆分（P1～P3）。\n选定架构路线基线：\n${excerpt}`, 3999, 3999);
      return startFlow({ ...defaultTask('design'), deliveryTarget: 'architecture', ...pmicContextualSubtasks('system', task),
        activeTierPreset: 'system_4mod', maturityStage: 'm1', sourceVerdict,
        task, accept: tierPresetAcceptance.system_4mod,
        basis: r.steps[0]?.coreBasis || '', ...reusableRunBasis(r) });
    }
    if (action === 'continueWinnerRun') {
      // Neither the original comparison task nor the check report belongs in the new work package.
      return startFlow({ ...defaultTask('design'), deliveryTarget: step.worker === 'architect' ? 'analysis' : 'cards', taskTier: 'subblock_opt',
        maturityStage: r.decisionDesk?.recommendedNextStage || maturityOf(r), sourceVerdict,
        task: short(`仅深化「${title}」，按本方案交付复算并优化关键参数。\n${excerpt}`, 3999, 3999),
        subtasks: [{ worker: step.worker, title, goal: '在所选方案内优化，按统一工况给出参数差异、裕量及复验步骤。' }],
        basis: r.steps[0]?.coreBasis || '', ...reusableRunBasis(r) });
    }
    const isWinner = step.id === verdict.picked?.id;
    return sandboxEditor({
      domain: sandboxDomain(step.worker),
      subject: short((pmicModuleName(r.task) || title).normalize('NFKC').replace(/[:\/\\\r\n\t]+|\.{2,}/g, ' ').trim().replace(/^\.$/, '') || '候选模块', 80, 80, ''),
      title, summary: short(excerpt, 5999, 5999), sourceJob: step.id, sourceRev: result.version, sourceHash: step.resultHash,
      changes: isWinner ? verdict.parameters.map((p) => ({
        ...p, before: p.before || '待核', why: '依据胜出方案的裁决建议，待独立验证。',
      })) : [],
      verdictRefParams: isWinner ? [] : verdict.parameters,
      checks: sandboxChecks(result, verdict.checks),
    });
  }
  function runDecisionDesk(r) {
    const desk = r.decisionDesk || {};
    const stage = maturityOf(r), done = ['done', 'approved'].includes(r.state);
    const retry = r.stale || ['failed', 'blocked', 'stopped', 'stale'].includes(r.state);
    const pending = r.summaryPaused || ['asking', 'review'].includes(r.state);
    const stance = desk.stance || (retry ? 'retry' : pending ? 'choice' : done ? 'done' : 'running');
    const fallbackLabel = { retry: '请复查本轮依据与执行情况', choice: '请核对交付与未决项',
      done: '本阶段成果已就绪', running: '等待本轮交付', release: '建议放行', return: '建议打回' };
    // Old snapshots can describe progress, but only the server may authorize a decision.
    return {
      ...desk, stage, stance, stanceLabel: desk.stanceLabel || fallbackLabel[stance],
      stanceReason: desk.stanceReason || r.humanReason || r.reasons?.[0] || '',
      needsDecision: desk.needsDecision ?? pending,
      headline: desk.headline || r.conclusionBrief || '',
      completed: desk.completed || r.steps.filter((s) => s.brief && ['done', 'approved', 'review'].includes(s.state)).map((s) => s.brief),
      blockers: desk.blockers || [], deferred: desk.deferred || [], draftCardTitles: desk.draftCardTitles || [],
      recommendedNextStage: Object.hasOwn(maturityStages, desk.recommendedNextStage) ? desk.recommendedNextStage :
        ({ m1: 'm2', m2: 'm3', m3: 'm4', m4: 'm4' }[stage] || 'm2'),
    };
  }
  function canAdvanceMaturity(r) {
    return r.flow !== 'distill' && (r.stale || ['done', 'approved', 'review', 'stale'].includes(r.state)) &&
      !r.steps.some((s) => ['running', 'queued', 'asking'].includes(s.state));
  }
  function advanceMaturityRun(id) {
    const r = runForAction(id);
    if (!r || !canAdvanceMaturity(r)) return tell('作业状态已更新，请重新核对。');
    const desk = runDecisionDesk(r), maturityStage = desk.recommendedNextStage || 'm2';
    const [stage, scope] = maturityStages[maturityStage];
    const compact = (text, limit = 112) => short(String(text).replace(/\s+/g, ' ').trim(), limit, 160);
    const subject = compact((pmicModuleName(r.task) || milestoneTitle(r)).trim().replace(/\s*[·\-—]\s*子模块设计$/, ''));
    const baseline = compact(r.conclusionBrief || '', 140);
    const pending = [...new Set([...desk.deferred, ...desk.blockers.map((b) => b.summary)].filter(Boolean))];
    const limit = baseline ? 3 : pending.length > 6 ? 5 : 6;
    const points = pending.slice(0, limit).map((text) => '- ' + compact(text));
    if (pending.length > limit) points.push(`- 另有 ${pending.length - points.length} 项，请逐项对照上轮裁决台核销。`);
    if (!points.length) points.push('- ' + compact(r.nextStep || (!baseline && desk.headline) ||
      '核对上一轮交付的适用工况与验证缺口。'));
    const task = [`开展「${subject}」${stage}深化迭代，重点核销上一轮挂账与待验证项：`,
      ...(baseline ? ['上轮基线：' + baseline] : []),
      ...points, '本轮重点：' + scope + '。', '逐项给出工况、依据、实算裕量和复验位置。',
      maturityStage === 'm4' ? '全部挂账与算式差异清零后再提交签核。' : '区分已核销项、阻塞项和仍待补证的假设。'].join('\n');
    const input = { ...defaultTask(r.flow), maturityStage, task, basis: r.steps[0]?.coreBasis || r.basis || '',
      ...reusableRunBasis(r), deliveryTarget: r.deliveryTarget || inferDeliveryTarget(r, ''),
      accept: '按上一轮挂账逐项列出结论、验证证据及剩余风险，注明与上一轮的差异。' };
    if (r.flow === 'design' && r.taskTier) Object.assign(input, pmicContextualSubtasks(r.taskTier, { moduleName: subject },
      isArchRouteEval(r) ? 'arch_eval' : r.steps.some((s) => s.worker === 'layout') ? 'layout' : 'circuit'));
    if (startFlow(input)) toast('已带入本轮挂账与可用依据，请核对后派工。');
  }
  function decisionButtons(r, desk) {
    if (projectReadOnly()) return '';
    const buttons = [];
    if (desk.canRelease) buttons.push(btn('releaseRunDecision', '🟢 ' + (desk.releaseMode === 'continue_and_approve' ?
      '带挂账放行 · 生成汇总并结案' : '放行并收下本轮成果（未决项转下轮挂账）'), r.id, desk.stance === 'release' ? 'primary' : 'secondary'));
    if (desk.canReturnFixes) buttons.push(btn('returnRunFixes', '🟠 打回问题步骤修改重核', r.id, desk.stance === 'return' ? 'primary' : 'secondary'));
    if (canAdvanceMaturity(r)) {
      const nextName = maturityStages[desk.recommendedNextStage]?.[0];
      const relayText = desk.recommendedNextStage === desk.stage
        ? `🚀 带挂账项进入下一轮（${nextName || '当前阶段'}深化）`
        : `🚀 带挂账项进入下一轮（推进至 ${nextName || '下一阶段'}）`;
      buttons.push(btn('advanceMaturityRun', relayText, r.id, desk.needsDecision ? 'ghost mini' : 'secondary'));
    }
    return buttons.join('');
  }
  function drillSubblockOpt(runId, stepId, blockerHint = '') {
    if (!pmic) return;
    const r = runForAction(runId);
    const step = r?.steps?.find((s) => s.id === stepId);
    if (!isDrillableBranch(r, step)) return tell('L2 支路或其上游交付尚未就绪，请刷新后重新选择。');
    if (r.localOnly || state.runs?.find((x) => x.id === r.id)?.localOnly)
      return tell('本轮包含限本机的依据，请选用允许随包带入的版次。');
    const mod = pmicModuleName(r.task);
    const branch = step.coreSubtask || role(step.worker).role;
    const isLayout = ['layout', 'rd_floorplan', 'rd_interconnect'].includes(step.worker);
    const routes = isLayout ? [
      ['对称匹配与低寄生走线', '比较匹配分组与走线路径，核算梯度失配、差分寄生偏差和回路压降。'],
      ['热与衬底噪声强化隔离', '按功率热源和开关回流路径评估隔离、屏蔽与间距，量化温差、耦合及面积增量。'],
      ['紧凑面积与过孔冗余折中', '比较金属利用与过孔冗余，核算面积、电流密度、单孔失效后的压降和热裕量。'],
    ] : [
      ['高带宽与低延迟性能破局', '重审关键路径和负载分配，量化带宽、传播延迟与恢复时间改善及稳定性代价。'],
      ['低静态功耗与高裕量鲁棒折中', '比较偏置和跨域配额调优策略，核算 Iq、失调与最坏 PVT 下的裕量。'],
      ['精简结构与自校准消减寄生', '比较路径精简或自校准对寄生与误差的改善，量化面积、启动和校准残差。'],
    ];
    const subtasks = routes.map(([route, goal], i) => ({
      worker: isLayout ? 'layout' : 'design',
      title: short(`方案${'ABC'[i]}：${route} · ${branch}`, 79, 79),
      goal: short(`围绕${branch}，${goal}`, 599, 599),
    }));
    const excerpt = (s) => short(latestResult(s)?.text?.trim() || s.brief ||
      (s.goal ? '交付待补充。原任务目标：' + s.goal : '待补充'), 1400, 1400);
    const sourceDrill = { runId: r.id, stepId: step.id, stepRev: resultVersion(step), frameRev: resultVersion(r.steps[0]) };
    const task = [
      `[L2 支路下钻竞标 · 作业 ${r.id} · 步骤 ${step.id} V${sourceDrill.stepRev} · 先导 V${sourceDrill.frameRev} · ${branch}]`,
      mod && `模块名称：${short(mod, 100, 100)}`,
      blockerHint && `卡点聚焦：${short(blockerHint, 500, 500)}`,
      `先导步节点契约摘录：\n${excerpt(r.steps[0])}`,
      `支路当前结论摘录：\n${excerpt(step)}`,
      '在相同端口、负载和工况下对比三条路线，注明参数出处和假设。若需调整跨域配额，请列出受影响的支路及复算条件。',
    ].filter(Boolean).join('\n');
    const metrics = isLayout ? '匹配误差、寄生、压降、电迁移裕量与面积' : '带宽、延迟、Iq、精度、稳定裕量与面积';
    const { include, personalIncludeRevs } = reusableRunBasis(r);
    const rev = r.coreArchRev ?? r.sourceArchRev, block = r.coreBlockId ?? r.sourceBlockId;
    const source = {};
    if (Number.isSafeInteger(rev) && rev > 0) {
      source.sourceArchRev = rev;
      if (typeof block === 'string' && block && [...block].length <= 48 && block === block.trim().replace(/\s+/g, ' ') &&
          !/[\x00-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]/u.test(block)) source.sourceBlockId = block;
    }
    return startFlow({ ...defaultTask('design'), taskTier: 'subblock_opt', deliveryTarget: 'analysis',
      maturityStage: r.maturityStage || 'm1', researcher: 'feasibility', reviewer: 'tech_challenge', summarizer: 'knowledge',
      ...source, sourceDrill, include, personalIncludeRevs, subtasks, workers: subtasks.map((s) => s.worker), task: short(task, 3999, 3999),
      accept: `按同一 PVT 和负载矩阵横向比较${metrics}。逐项列出基线、目标、三方案计算值与单位、最坏工况余量和代价，给出首选、备选、淘汰依据及复验点。` });
  }
  function decisionPanel(r, desk, buttons) {
    const direction = ['release', 'return'].includes(desk.stance);
    const title = direction ? (desk.stance === 'release' ? '🟢' : '🟠') + ' AI 建议方向：' + desk.stanceLabel :
      desk.stance === 'done' ? (r.state === 'approved' ? '✅ 本阶段成果已放行' : '✅ 本阶段成果已就绪') : desk.stanceLabel;
    const list = (values) => `<ul>${values.map((v) => `<li>${h(v)}</li>`).join('')}</ul>`;
    const stage = maturityStages[desk.stage];
    return `<section class="pmic-decision-desk" id="pmicDecisionDesk">
      <div class="row"><h2 title="主工程师 10 秒裁决台">本轮重点与裁决台</h2>${stage ? tag(stage[0] + ' · ' + stage[2], 'info') : ''}</div>
      <div class="pmic-stance" data-stance="${h(desk.stance)}"><strong>${h(title)}</strong>
        ${desk.stanceReason ? `<span${r.humanReason === desk.stanceReason ? ' class="pmic-run-diag"' : ''}>${h(desk.stanceReason)}</span>` : ''}</div>
      <div class="pmic-decision-grid">
        <section><h3>🎯 核心重点结论</h3><p>${h(desk.headline || '尚无结论摘要，请核对步骤交付。')}</p>
          ${r.nextStep ? `<small>建议下一步 · ${h(r.nextStep)}</small>` : ''}</section>
        <section><h3>✅ 已完成什么</h3>${desk.completed.length ? list(desk.completed) :
          `<p>${h(r.done)} / ${r.steps.length} 步已交付</p>`}
          ${desk.draftCardTitles.length ? `<p>拟沉淀候选经验卡（${desk.draftCardTitles.length} 张）：</p>
            <div class="hgroup">${desk.draftCardTitles.map((t) => tag(t, 'info')).join('')}</div>` : ''}</section>
        <section><h3>⏳ 还需要完成什么</h3>
          ${desk.blockers.map((b) => `<p>${tag((b.severity === 'major' ? '真断点' : '轻微/可挂账') +
            (b.stepId ? ' · ' + b.stepId : ''), b.severity === 'major' ? 'issue' : 'info')} ${h(b.summary)}${b.stepId &&
              isDrillableBranch(r, r.steps.find((s) => s.id === b.stepId))
              ? drillButton(r, b.stepId, b) : ''}</p>`).join('')}
          ${desk.deferred.length ? `<p>挂账至后续阶段（本轮按宽容度不拦截）：</p>${list(desk.deferred)}` : ''}
          ${!desk.blockers.length && !desk.deferred.length ? `<p>${h(desk.needsDecision ? '请核对本轮交付后裁决。' :
            desk.stance === 'running' ? '等待其余步骤交付。' : '暂无列明的挂账项。')}</p>` : ''}</section>
      </div>
      ${buttons ? `<div class="pmic-decision-actions">${buttons}</div>` : ''}</section>`;
  }
  function decisionDialog(r, decision, title, content, success) {
    const release = decision === 'release';
    let request;
    return subModal(title, `<div id="runDecisionForm" class="stack compact"><strong>${h(milestoneTitle(r))}</strong>
      ${content}</div>`, release ? '确认放行' : '确认打回', async (fd) => {
      const targetStepIds = fd.getAll('targetStepIds');
      if (!release && !targetStepIds.length) throw Error('请至少选择一个需要重核的执行步骤。');
      const payload = { action: 'resolveRunDecision', runId: r.id, decision,
        expectedStepRevs: Object.fromEntries(r.steps.map((s) => [s.id, s.rev])),
        ...(!release ? { targetStepIds } : {}), note: fd.get('note').trim(), confirmed: true };
      const signature = JSON.stringify(payload);
      if (request?.signature !== signature) {
        const latest = runForAction(r.id);
        if (!latest?.decisionDesk?.[release ? 'canRelease' : 'canReturnFixes'] ||
            latest.decisionDesk.releaseMode !== r.decisionDesk.releaseMode || latest.steps.length !== r.steps.length ||
            r.steps.some((s, i) => s.id !== latest.steps[i]?.id || s.rev !== latest.steps[i]?.rev))
          throw Error('作业已变化，请关闭并重新核对裁决台。');
        request = { signature, rid: uid() };
      }
      await mutation(payload, request.rid);
      close();
      await refresh(project(), true);
      toast(success);
    });
  }
  function releaseRunDecision(runId) {
    const r = runForAction(runId);
    if (!r?.decisionDesk?.canRelease || projectReadOnly()) return tell('当前作业不可放行，请核对最新状态。');
    const continued = r.decisionDesk.releaseMode === 'continue_and_approve';
    const destination = r.deliveryTarget === 'architecture' ? '架构稿存入项目架构，风险保留待验证。' :
      r.deliveryTarget === 'analysis' ? '收下本轮专项分析报告，不自动建卡。' : '候选卡存入知识库待核区，核实前不生效。';
    const effect = continued ? '将调用 1 次汇总岗模型生成最终' + (r.deliveryTarget === 'architecture' ? '架构稿' : '知识稿') +
      '，汇总通过算式检查后自动放行结案。' : '0 次模型调用，直接放行结案。';
    return decisionDialog(r, 'release', '放行本轮成果', note(effect + destination +
      '未决项保留在挂账清单，供下轮核销。', continued) + field('放行备注（可选）', 'note', '', 3000, '记录放行依据或后续核销条件'),
      continued ? '已授权汇总，完成后请核对放行结果。' : '已放行本轮成果，未决项保留供下轮核销。');
  }
  function returnRunFixes(runId) {
    const r = runForAction(runId);
    if (!r?.decisionDesk?.canReturnFixes || projectReadOnly()) return tell('当前作业不可打回，请核对最新状态。');
    const { blockers } = runDecisionDesk(r);
    const work = r.steps.filter((s) => s.phase === 'work' &&
      (s.resultVersion > 0 || s.history?.some((x) => x.kind === 'result') || ['review', 'done'].includes(s.state)));
    const targets = work.filter((s) => blockers.some((b) => b.stepId === s.id));
    if (!targets.length) targets.push(...work);
    if (!targets.length) return tell('暂无可打回的已交付执行步骤，请刷新作业。');
    const major = new Set(blockers.filter((b) => b.severity === 'major').map((b) => b.stepId));
    const hasMajor = targets.some((t) => major.has(t.id));
    const choices = targets.map((s) => {
      const issue = blockers.find((b) => b.stepId === s.id && (!major.has(s.id) || b.severity === 'major'));
      return `<label class="check"><input type="checkbox" name="targetStepIds" value="${h(s.id)}"
        ${!hasMajor || major.has(s.id) ? 'checked' : ''}>
        <span><b>${h(s.id)} · ${h(issue?.stepTitle || s.coreSubtask || role(s.worker).name)}</b>
          <small>${h(issue?.summary || s.brief || '请补充本步需要修改的内容。')}</small></span></label>`;
    }).join('');
    return decisionDialog(r, 'return_fixes', '打回问题步骤修改重核',
      note('所选步骤将重新执行并触发下游复核，消耗模型额度。退回预研会连带重做后续执行步骤。', true) +
      `<fieldset><legend>选择需要修改的执行步骤</legend>${choices}</fieldset>` +
      field('补充修改指示（可选）', 'note', '', 3000, '明确需要重算的工况、约束或证据', 3),
      '已打回所选步骤，修改后将重新复核。');
  }
  function runContent(r) {
    const id = r.id, publishable = canPublishRunArch(r);
    const desk = pmic && runDecisionDesk(r);
    const buttons = pmic && decisionButtons(r, desk);
    const diagnosis = pmic && r.humanReason ? (desk.stanceReason === r.humanReason ? '' :
      `<div class="pmic-run-diag">${note(r.humanReason, true)}</div>`) :
      (r.reasons || []).filter((x) => !pmic || x !== desk.stanceReason).map((x) => note(x, true)).join('');
    let actions = btn('resume', pmic && canAdvanceMaturity(r) ? '沿用原计划另开一轮' : '带入下一轮', r.id, 'mini');
    if (pmic && !projectReadOnly()) {
      const refreshStep = r.steps?.find((s) => s.canRefreshRetry);
      if (refreshStep) actions += refreshRetryButton(refreshStep, r, '↻ 按最新依据重试失败步');
      if (!r.dismissed && (['failed', 'blocked', 'stopped'].includes(r.state) || r.stale || r.summaryPaused || r.decisionDesk?.needsDecision))
        actions += btn('dismissRun', '✕ 关闭此待办', r.id, 'mini ghost');
    }
    const title = pmic ? milestoneTitle(r) : flows[r.flow];
    const waves = pmic && workWaves(r.steps);
    const diagram = pmic ? graph(r.steps, false, {
      deliveryTarget: r.deliveryTarget, flow: r.flow, sinkDone: ['done', 'approved'].includes(r.state),
    }) : graph(r.steps);
    const plan = pmic ? `<details class="pmic-plan-drawer"><summary>查看原始派工计划、验收条件与岗位协作流程（${r.done}/${r.steps.length} 步已交付）</summary>
      <p class="wrap">${h(r.task)}</p>${r.accept ? `<p class="muted wrap">验收　${h(r.accept)}</p>` : ''}${diagram}</details>` :
      clamp(r.task, 'run:' + id, 5, 'p') + (r.accept ? clamp('验收　' + r.accept, 'run:' + id + ':accept', 4, 'p', 'muted wrap') : '');
    return `<div class="row"><b>${h(title)} · 目标 R${r.goalRev}</b>${r.stale ? status('stale') : status(r.state)}
 ${pmic ? tag(targetName(r), 'info') : ''}${pmic && r.taskTier ? tag(taskTierLabel(r), 'ok') : ''}${publishable ? btn('publishRunArch', '存入项目架构', r.id, 'mini secondary') : ''}</div>
 ${pmic ? decisionPanel(r, desk, buttons) + verdictCard(r) : ''}
 ${pmic && !r.decisionDesk && r.summaryPaused && r.pausedCheckId ? `<div class="hint attn row">汇总已暂停，待验证项将保留在风险章节。
 ${btn('operate', '直接继续汇总（保留待验证风险）', r.pausedCheckId + '|continueSummary', 'mini',
    `data-rev="${h(r.pausedCheckRev)}" data-check-id="${h(r.pausedCheckId)}" data-paused-run="${h(r.id)}"`)}</div>` : ''}
 ${pmic && isModuleScopedRun(r) && r.taskTier !== 'subblock_opt' ? moduleArchRunBar(r) : ''}
 ${plan}
 ${diagnosis}${pmic ? '' : diagram}
 <div class="row"><span class="muted tight">${r.done}/${r.steps.length} 步已交付 · ${pmic && r.deliveryTarget === 'analysis' ?
    '交付分析报告，不自动建卡' : pmic && r.deliveryTarget === 'architecture' ? '汇总稿归入项目架构' : '知识稿进入待核区'}</span>
 ${actions}</div>
 <div${pmic ? ' data-run-steps' : ''}>${r.steps.map((s) => stepHtml(s, r, publishable, waves)).join('')}</div>${buttons ? `<footer class="pmic-decision-footer">${buttons}</footer>` : ''}`;
  }
  // Patch siblings only. Even a temporary move into a template blurs a focused editor.
  function patchAround(kept, replacement) {
    while (kept.previousSibling) kept.previousSibling.remove();
    while (kept.nextSibling) kept.nextSibling.remove();
    while (replacement.previousSibling) kept.before(replacement.parentNode.firstChild);
    while (replacement.nextSibling) kept.after(replacement.parentNode.lastChild);
  }
  function patchRunReader(pane, r) {
    const body = runContent(r);
    pane.displayedRun = r;
    if (pane.lastBody === body) return;
    const scroll = pane.scrollTop, focused = document.activeElement;
    const steps = new Map([...pane.querySelectorAll('.task-block')].map((step) => [step.dataset.step, step]));
    const next = document.createElement('template');
    next.innerHTML = body;
    const nextPlan = next.content.querySelector('.pmic-plan-drawer');
    if (nextPlan && pane.querySelector('.pmic-plan-drawer[open]')) nextPlan.open = true;
    const nextVerdictFold = next.content.querySelector('#pmicVerdictCard details');
    if (nextVerdictFold && pane.querySelector('#pmicVerdictCard details[open]')) nextVerdictFold.open = true;
    const previousScheme = pane.querySelector('[data-verdict-scheme]');
    const nextScheme = next.content.querySelector('[data-verdict-scheme]');
    if (previousScheme && nextScheme && previousScheme.closest('[data-verdict-check]').dataset.verdictCheck ===
        nextScheme.closest('[data-verdict-check]').dataset.verdictCheck &&
        [...nextScheme.options].some((o) => o.value === previousScheme.value)) nextScheme.value = previousScheme.value;
    const acting = $('panel').open && $('panelForm')?.dataset.stepId;
    const previousList = pane.querySelector('[data-run-steps]'), nextList = next.content.querySelector('[data-run-steps]');
    const sameSteps = previousList && previousList.children.length === nextList.children.length &&
      [...nextList.children].every((step, i) => previousList.children[i].dataset.step === step.dataset.step);
    const drawerKey = (el) => el.matches('.pmic-step-meta, .calc-summary, .read-audit, .step-context, .step-history') ?
      el.className : el.querySelector('summary')?.textContent;
    for (const step of [...nextList.children]) {
      const prior = steps.get(step.dataset.step);
      if (step.dataset.step === acting) step.classList.add('is-acting');
      if (!prior) continue;
      // Follow a new asking/failed state, except where the reader changed the previous default.
      if (prior.open !== prior.hasAttribute('data-default-expanded') || step.dataset.step === acting) step.open = prior.open;
      // Introducing a card preview must not transfer the metadata drawer's open state to a new card.
      const nested = new Map([...prior.querySelectorAll('details')].map((el) => [drawerKey(el), el]));
      for (const el of step.querySelectorAll('details')) {
        const priorEl = nested.get(drawerKey(el));
        if (!priorEl) continue;
        if (el.classList.contains('calc-summary') && priorEl.open === priorEl.hasAttribute('data-default-expanded')) continue;
        el.open = priorEl.open;
      }
      if (sameSteps && prior.isEqualNode(step)) continue;
      const edit = prior.querySelector('[data-choice]'), choice = step.querySelector('[data-choice]');
      if (edit && choice?.dataset.choice === edit.dataset.choice && choice.querySelector('textarea') && edit.querySelector('textarea')) {
        if (sameSteps) patchAround(edit, choice);
        else choice.replaceWith(edit);
      } else if (sameSteps) prior.replaceWith(step);
    }
    if (sameSteps) patchAround(previousList, nextList);
    else {
      pane.replaceChildren(next.content);
      if (focused?.isConnected && pane.contains(focused)) focused.focus({ preventScroll: true });
    }
    pane.lastBody = body;
    pane.scrollTop = scroll;
    if (acting) $('panelForm').dispatchEvent(new Event('readerUpdated'));
  }
  if (pmic) document.addEventListener('selectionchange', () => $('flowReader')?.applyPending?.());
  // The reader belongs to the project page, independently of the open feedback sheet.
  // A late response cannot overwrite a newly selected run, even after a project switch.
  async function refreshRunReader(id) {
    const pane = $('flowReader'), epoch = projectEpoch;
    if (page !== 'flow' || flowView !== 'run' || id !== selectedRunId || pane?.dataset.runid !== id) return;
    if (!pane.request) {
      pane.addEventListener('compositionstart', () => { pane.composing = true; });
      pane.addEventListener('compositionend', () => {
        pane.composing = false;
        requestAnimationFrame(() => pane.applyPending?.());
      });
    }
    const request = pane.request = (pane.request || 0) + 1;
    const active = () => pane.isConnected && epoch === projectEpoch && !stopped &&
      page === 'flow' && flowView === 'run' && selectedRunId === id;
    const live = () => request === pane.request && active();
    try {
      const r = await get('run', { id });
      if (!live()) return;
      if (r.id !== id) throw Error('作业已变化，请重新选择。');
      pane.pendingRun = r;
      pane.applyPending = () => {
        if (pane.composing || readerRange(pane)) return;
        delete pane.applyPending;
        delete pane.pendingRun;
        if (active()) patchRunReader(pane, r);
      };
      pane.applyPending();
      return pane;
    } catch (error) {
      if (!live()) return;
      if (pane.lastBody) toast(error.message, true);
      else pane.innerHTML = note(error.message, true) + btn('selectFlowRun', '重新读取', id, 'mini');
    }
  }
  async function openRun(id, soft = false) {
    if (pmic) {
      if (!soft) return nav('runs', { runId: id });
      return refreshRunReader(id);
    }
    const current = guardUI(!soft), request = seq;
    const r = await get('run', { id });
    if (!current() || (soft && (request !== seq || !$('panel').open || $('panelForm')?.dataset.runid !== id))) return;
    const body = runContent(r);
    if (soft) {
      const mainPane = $('panelForm').querySelector('.dialog-main'), pane = mainPane.querySelector('.inside');
      const prev = $('panel').scrollTop, mainScroll = mainPane.scrollTop;
      const focused = document.activeElement;
      const editing = focused?.closest('[data-choice]')?.dataset.choice;
      const priorSelection = editing && focused.tagName === 'TEXTAREA' ?
        [focused.selectionStart, focused.selectionEnd] : null;
      const open = new Map([...pane.querySelectorAll('.task-block')].map((s) => [s.dataset.step, s.open]));
      pane.innerHTML = body;
      pane.querySelectorAll('.task-block').forEach((x) => {
        if (open.has(x.dataset.step)) x.open = open.get(x.dataset.step);
      });
      const activeSubStepId = companion?.stepId;
      if (activeSubStepId) pane.querySelector('.task-block[data-step="' + CSS.escape(activeSubStepId) + '"]')?.classList.add('is-acting');
      if (editing) {
        const box = pane.querySelector('[data-choice="' + CSS.escape(editing) + '"]');
        const input = box?.querySelector(priorSelection ? 'textarea' :
          focused.tagName === 'INPUT' ? 'input[value="' + CSS.escape(focused.value) + '"]' : 'button');
        input?.focus({ preventScroll: true });
        if (input && priorSelection) input.setSelectionRange(...priorSelection);
      }
      $('panel').scrollTop = prev;
      mainPane.scrollTop = mainScroll;
    } else {
      modal('本轮进度与交付', body, '', null, true);
      $('panelForm').dataset.runid = id;
    }
    return $('panelForm');
  }
  async function operate(key, label, rev) {
    const [id, op] = key.split('|'),
      r = state.runs.find((v) => v.steps.some((s) => s.id === id));
    let t = r?.steps.find((s) => s.id === id);
    if (t && t.rev !== Number(rev)) {
      // A fast follow-up can finish after the list snapshot but before the dialog loads.
      // Never upgrade the clicked revision. Confirm that exact revision is still current.
      const epoch = projectEpoch,
        serial = modalSerial,
        detail = await get('run', { id: r.id });
      if (epoch !== projectEpoch || serial !== modalSerial) return;
      t = detail.steps.find((s) => s.id === id);
      if (detail.stale && op !== 'stop') throw Error('原工作依据已变，请先复核。');
    }
    if (!t || t.rev !== Number(rev)) throw Error('原步骤已变化，请刷新。');
    const pay = ['ask', 'return', 'retry', 'continueSummary'].includes(op);
    let hint = '将使用本机模型额度。返工可能使关联步骤重新核验。';
    if (op === 'approve') hint = pmic ? '确认放行当前步骤交付。' : '仅接收本版工作材料。不会把 AI 结论提升为规则或批准工程写入。';
    else if (op === 'stop') hint = '停止当前步骤，不能撤回已发出的请求。';
    else if (op === 'retry' && t.resolvedModel)
      hint = '将按本步派工时冻结的模型配置（' + modelLabel(t.resolvedModel) + '）重新执行并消耗额度；若已在设置中更换模型或调低推理强度，请关闭此窗并点击「带入下一轮」。';
    const body =
      note(hint, pay) +
      field(
        '本次意见',
        'note',
        '',
        3000,
        '指出对象、边界或需要重验的地方',
        4,
        ['ask', 'return', 'approve'].includes(op),
      ) +
      (pmic ? '' : check('confirm', pay ? '已核对输入与额外模型调用。' : '已核对本次操作和版本。'));
    subModal(id + ' · ' + label, body, label, async (fd, f) => {
      if (!pmic && !fd.has('confirm')) throw Error('请先确认本次操作。');
      await mutation(
        { action: 'work', op, id, rev: t.rev, note: fd.get('note'), confirmed: true },
        (f.dataset.rid ||= uid()),
      );
      if (pmic && $('flowReader')?.dataset.runid === r.id) {
        close();
        await refresh(project(), true);
      } else if ($('panel').open && $('panelForm')?.dataset.runid === r.id && !$('subPanel')?.hidden) {
        closeSubPanel(true);
        if (await refresh(project(), true)) await openRun(r.id, true);
      } else {
        close();
        if (await refresh(project(), true)) await openRun(r.id);
      }
    }, { stepId: id, quoteTarget: 'note' });
  }
  async function previous() {
    const current = guardUI(true);
    const data = await get('previous');
    if (!current()) return;
    const body =
      note('仅列当前工作区同名项目中允许整理的本机成果。') +
      data.jobs
        .map(
          (t) =>
            `<div class="lineage"><b>${h(t.id)} · V${t.version}</b>${clamp(t.title, 'previous:' + t.id + ':' + t.version, 2)}<div class="buttonbar">${btn('collect', '摘录为待核卡', t.id + '|' + t.version, 'mini')}</div></div>`,
        )
        .join('');
    modal(
      '从同项目交付摘取',
      body +
        (data.jobs.length ? '' : empty('没有可摘取的独立交付', pmic ? '可在「AI 作业」中从已交付步骤提炼经验。' : '从工作记录选择本轮知识稿，或手动保存资料。')),
    );
  }
  function collect(key) {
    const [job, ver] = key.split('|');
    subModal(
      '待核收录 · ' + job + ' V' + ver,
      note('摘取结论和边界。收录只保存在待核区。') +
        field('指定原文（可选）', 'excerpt', '', 12000, '留空则整理完整交付，选取片段请保留原字。', 4),
      '收录为待核卡',
      async (fd, f) => {
        await mutation(
          { action: 'collect', job, version: +ver, confirmed: true, excerpt: fd.get('excerpt') || null },
          (f.dataset.rid ||= uid()),
        );
        close();
        page = 'memory';
        resetMemoryFilters('draft');
        await refresh(project(), true);
        toast('收录完成，重复来源不重复建卡。');
      },
      { stepId: job, quoteTarget: 'excerpt' },
    );
  }

  const bytes = (n) =>
    n >= 1048576
      ? (n / 1048576).toFixed(2) + ' MiB'
      : n >= 1024
        ? (n / 1024).toFixed(1) + ' KiB'
        : (n || 0) + ' B';
  const checkNames = { passed: '记录通过', unverified: '尚未核实', failed: '未通过' };
  const testTip = () =>
    state.hasTrial
      ? `<section class="panel"><div class="kicker">本机隔离副本 · 只读</div><h2>原理图与版图</h2>
 <p class="subtext">原生提取的图形、器件参数、引脚和连接矩阵。与当前项目分开，不能提交为本版成果。</p><div class="hero-act">${btn('trial', '查看双视图 ↗', '', 'secondary')}${btn('trialDownload', '下载只读版', '', 'plain')}</div></section>`
      : '';
  async function downloadReviewPage(id, snapshot, current) {
    // Lists carry the digest, while an open review tracks edits to its localSource in place.
    const tile = Object.hasOwn(snapshot, 'localSourceDigest');
    const latest = tile ? (await get('reviews')).items.find((item) => item.id === id) : await get('review', { id });
    if (!current()) return;
    const { rev, sha, state } = snapshot;
    if (!latest || latest.id !== id || latest.sha !== sha || latest.rev !== Number(rev) || latest.state !== state)
      throw Error('材料已更新，请刷新后重新打开最新版。');
    const source = (value) => JSON.stringify(value || {}, Object.keys(value || {}).sort());
    if (tile ? (latest.localSourceDigest || '') !== snapshot.localSourceDigest
             : source(latest.localSource) !== source(snapshot.localSource))
      throw Error('本机原始文件位置标注已变化，请刷新并核对最新标注后再下载离线网页。');
    return file('page', { id, sha, rev });
  }
  function reviewTile(d) {
    const checks = d.checks,
      bad = checks.filter((x) => x.status === 'failed').length,
      good = checks.filter((x) => x.status === 'passed').length;
    const old = d.state === 'approved' && !d.isCurrent;
    return `<article class="tile" data-review="${h(d.id)}"><div class="row"><div class="cardline">${status(d.state)}${d.isCurrent ? tag('当前接收版', 'ok') : old ? tag('历史节点') : ''}<small>${h(d.subject)}　${d.major ? 'V' + h(d.major) + ' · ' : ''}r${h(d.rev)}</small></div><small class="mono">${h(d.sha.slice(0, 12))}</small></div>
 ${d.shared ? tag(d.origin === 'peer' ? '只读交接 · ' + team.owner(d) : '已共享 · ' + team.owner(d), 'info') : d.domain ? tag(team.owner(d)) : ''}
 ${titleLink('reviewOpen', d.title, d.id, 'tile')}${clamp(d.summary, 'review:' + d.id + ':' + d.rev, 3, 'p', 'excerpt')}
 <div class="cardline">${tag(d.hasGeometry ? '含图形或波形' : '文字与参数', d.hasGeometry ? 'info' : '')}${tag(d.changes.length + ' 项申报参数')}${tag('通过 ' + good + '　待核 ' + (checks.length - good - bad) + '　未过 ' + bad, bad ? 'issue' : good !== checks.length || !checks.length ? 'warn' : 'ok')}${d.sourceJob ? tag(d.sourceJob + ' V' + d.sourceRev) : ''}</div>
 <div class="tail">${h(smallDate(d.updatedAt))} · ${d.feedback.length} 条意见${state.collab?.enabled && team.writable(d) && !d.shared && d.state === 'approved' ? btn('teamPublish', '交接给团队', d.id, 'mini secondary') : ''}
 ${btn('forkSandbox', '派生本机验证/微调', d.id, 'mini ghost')}
 ${pmic && d.hasGeometry ? btn('drawingToSignalFlow', '🔀 提取信号流图', referenceKey(d), 'mini secondary') : ''}
 ${d.localSourceDigest ? tag('离线网页包含本机原始文件位置，转发前请核对。', 'warn') : ''}
 ${btn('jobPage', '下载网页', d.id, 'mini ghost', `data-rev="${h(d.rev)}" data-sha="${h(d.sha)}" data-state="${h(d.state)}" data-local-source-digest="${h(d.localSourceDigest || '')}"`)}${btn('reviewOpen', d.state === 'proposed' ? '进入审阅 →' : '图纸与意见', d.id, 'mini')}</div></article>`;
  }
  const sandboxDomains = () => state.collab?.domains || {
    circuit: '电路设计', layout: '版图设计', architecture: '系统与架构', verification: '验证与测试',
  };
  function sandboxTile(s) {
    return `<article class="tile sandbox-tile" data-sandbox="${h(s.id)}">
      <div class="row"><div class="cardline">${tag('本机沙盒 · ' + sandboxDomains()[s.domain], 'warn')}
      <small>${h(s.subject)}　r${h(s.rev)}</small></div><small>${h(smallDate(s.updatedAt || s.at))}</small></div>
      ${clamp(s.title, 'sandbox:' + s.id, 2, 'h3', '')}${clamp(s.summary, 'sandbox:' + s.id + ':' + s.rev, 3, 'p', 'excerpt')}
      <div class="cardline">${s.hasGeometry ? tag('含图形或波形', 'info') : ''}${tag((s.changes || []).length + ' 项推演参数')}
      ${tag((s.checks || []).length + ' 条独立验证记录')}</div>
      <div class="tail">${btn('reviewOpen', '查看四视图推演', s.id, 'mini secondary')}
      ${btn('editSandbox', '继续推演修改', s.id, 'mini')}
      ${pmic && s.hasGeometry ? btn('drawingToSignalFlow', '🔀 提取信号流图', sandboxKey(s), 'mini secondary') : ''}
      ${pmic ? btn('sandboxToProposal', '以此沙盒稿起草工程候选版', s.id, 'mini secondary') : ''}
      ${btn('delSandbox', '删除沙盒稿', s.id, 'mini ghost')}
      ${pmic && !state.collab?.enabled ? btn('promoteSandboxBaseline',
        sandboxFullyVerified(s) ? '⚡ 一键晋升基线' : '⚡ 确认并晋升基线（待补验）', s.id, 'mini primary') : ''}${
        team.canCoSync(s) ? btn('teamCoSync', pmic ? '发送沙盒示意稿与协同需求' : '定稿并同步给负责人 →', s.id, 'mini primary') : ''}</div></article>`;
  }
  function reviewsPage() {
    const items = reviewData.items,
      sandboxes = reviewData.sandboxes || [],
      s = reviewData.scratch,
      accepted = items.filter((d) => d.state === 'approved'),
      pending = items.filter((d) => d.state !== 'approved');
    const compactPending = pmic && !pending.length && (accepted.length > 0 || sandboxes.length > 0);
    const compactSandbox = pmic && !sandboxes.length && (accepted.length > 0 || pending.length > 0);
    const compactAccepted = pmic && !accepted.length && !pending.length && sandboxes.length > 0;
    const section = (title, count, body, css, compact, intro = '') => {
      const summary = `<h2>${title}</h2>${count}`;
      const list = intro + `<div class="cv-list">${body}</div>`;
      return `<section class="panel${css}${compact ? ' review-empty' : ''}">` +
        (compact ? `<details><summary class="panel-head">${summary}</summary>${list}</details>` :
          `<div class="panel-head">${summary}</div>${list}`) + '</section>';
    };
    const receipt = (s.units || [])
      .slice(0, 10)
      .map(
        (r) =>
          `<div class="lineage"><b>${h(smallDate(r.updated))} · ${h(r.state === 'sealed' ? '已留证' : r.state === 'cleaned' ? '已清退' : '待核对')}</b><p class="tight wrap">${h(r.reason)} 释放 ${h(bytes(r.releasedBytes))}</p><div class="mono">${h(r.id)}</div>${(r.kept || []).map((v) => `<p class="mono wrap">${h(v.name)} · ${h(v.sha256)}</p>`).join('')}</div>`,
      )
      .join('');
    return (
      heading(
        pmic ? '图纸与验证' : '工程审阅',
        '核对同版图纸、参数与验证依据。仅接收材料，正式设计库保持原样。',
        btn('newSandbox', '＋ 本机跨模块沙盒', '', 'secondary') +
        btn('newReview', '＋ 提交候选版', '', 'primary'),
      ) +
      `${pmic ? '' : '<div class="grid">'}<div class="stack">
 ${section('修订与待审阅', tag(pending.length + ' 项', pending.length ? 'warn' : '') +
    (compactPending ? '<small class="muted">当前无待审候选稿</small>' : ''),
    pending.map(reviewTile).join('') || empty('还没有候选稿', '从' + (pmic ? '「AI 作业」' : '工作记录') + '提报，或直接提交同版的图纸、波形和参数。'), compactPending ? '' : ' strong', compactPending)}
 ${section(compactSandbox ? '本机独立验证与跨模块微调（仅本机可见）' : '本机独立验证与跨模块微调（仅本机可见 · 暂不同步项目主线）', tag(sandboxes.length + ' 份'),
    sandboxes.map(sandboxTile).join('') || empty('暂无本机沙盒稿', '可从任意职责域开始推演，或从' + (pmic ? '「AI 作业」带入交付。' : '工作记录带入 AI 交付。')),
    ' sandbox-panel', compactSandbox, `<p class="subtext">${pmic ? '在本机核对波形、微调参数。核实后可起草工程候选版，或向团队负责人发送沙盒示意稿与协同需求。' :
    '版图后仿自验、前仿波形对比与电路参数微调可随时在此独立开展，不受团队「验证与测试 / 电路设计」席位锁定；确认效果后再同步给对应负责人审批合入主体。'}</p>`)}
 ${section('已接收的关键版本', tag(accepted.length + ' 版'),
    accepted.map(reviewTile).join('') || empty('尚未留版', '接收后保留同版材料、网页、依据指纹和审阅意见。'), '', compactAccepted)}` +
      (pmic ? `<details class="panel pmic-maint-drawer">
 <summary class="row"><span>验证缓存与本机隔离副本维护</span>${tag('已释放 ' + bytes(s.releasedBytes), 'ok')}</summary>
 <div class="stack compact">${testTip()}<section id="validationCache">` : `</div>
 <div class="stack">${testTip()}<section class="panel"><h2>一次工程交付</h2>
 <div class="workflow-row"><b>1　候选区试改</b><p>每个对象仅维护一份候选。小修替换候选内容，保留退回意见与版本摘要。</p></div>
 <div class="workflow-row"><b>2　工程师逐项审阅</b><p>点击图形或参数定位问题。退回后可带着建议生成下一轮任务，提交前可检查输入。</p></div>
 <div class="workflow-row"><b>3　按指纹接收</b><p>默认保留在本机，明确交接后同步给团队。任何失败记录都要先退回。</p></div></section>
 <section class="panel" id="validationCache"><div class="panel-head"><h2>验证缓存</h2>${tag('已释放 ' + bytes(s.releasedBytes), 'ok')}</div>`) + `
 <p class="subtext">${s.sealed || 0} 份摘要已保留　·　${(s.active || 0) + (s.retained || 0)} 项待核实。CSV 上传副本留证后自动释放，用户原文件不变。</p>
 <p class="tight">${s.orphanCount ? s.orphanCount + ' 份未引用的摘要，合计 ' + bytes(s.orphanBytes) : '没有可清理的孤立缓存。'}</p>
 ${s.unverifiedCount ? note(s.unverifiedCount + ' 份摘要缺少完整的封存身份记录，已保留。') : ''}
 <div class="hero-act">${btn('cleanupOrphans', '清理未引用的孤立缓存', '', 'secondary', s.orphanCount ? '' : 'disabled')}</div>
 ${receipt ? '<details><summary>最近的留证回执</summary>' + receipt + '</details>' : ''}</section></div>${pmic ? '</details>' : ''}</div>`
    );
  }
  async function cleanupOrphans() {
    const pid = project(),
      epoch = projectEpoch,
      s = reviewData.scratch;
    if (!s.orphanCount || s.projectId !== pid) return;
    if (!confirm(
      '清理当前项目中未被候选和历次接收版引用的 ' + s.orphanCount + ' 份波形摘要（' +
      bytes(s.orphanBytes) + '）？只处理工作台登记的验证缓存。原文件不变，清理后需重新导入 CSV 才能生成摘要。',
    )) return;
    try {
      const result = await mutation({ action: 'cleanupOrphans', confirmed: true, snapshot: s.cleanupSnapshot });
      if (epoch !== projectEpoch) return;
      toast('已清理 ' + result.cleaned + ' 份摘要，释放 ' + bytes(result.releasedBytes) +
        (result.skipped ? '。另有 ' + result.skipped + ' 项未清理，请核对文件身份与占用。' : '。'));
    } finally {
      if (epoch === projectEpoch) await refresh(pid, true);
    }
  }
  function reviewRow(group, r = {}) {
    const item = (name, label, max = 160, req = false) =>
      `<input type="text" name="${name}" value="${h(r[name] ?? '')}" placeholder="${h(label)}" aria-label="${h(label)}" maxlength="${max}" ${req ? 'required' : ''}>`;
    const isCheck = group === 'checks';
    return `<div class="form-row ${isCheck ? 'checkrow' : ''}" data-row="${group}">${item('name', isCheck ? '验证项目' : '器件 / 参数', 160, true)}
 ${
   isCheck
     ? `<select name="status" aria-label="核验状态">${['unverified', 'passed', 'failed'].map((s) => option(s, checkNames[s], r.status)).join('')}</select>${item('detail', '工况、实测值、依据或缺口', 2000, true)}`
     : item('before', '原值', 1000, true) +
       item('after', '新值', 1000, true) +
       item('unit', '单位', 64) +
       item('why', '变更理由', 1200, true)
 }
 ${btn('delRow', '×', '', 'plain', 'aria-label="移除此行"')}</div>`;
  }
  async function readLocal(input, ext) {
    const f = input.files[0];
    if (!f) return null;
    if (!f.name.toLowerCase().endsWith('.' + ext) || !f.size || f.size > 8388608)
      throw Error('请选择非空且不超过 8 MiB 的 .' + ext + ' 文件。');
    try {
      return new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(await f.arrayBuffer());
    } catch {
      throw Error('请用 UTF-8 编码保存本机文件。');
    }
  }
  async function shaText(s) {
    const sum = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
    return [...new Uint8Array(sum)].map((x) => x.toString(16).padStart(2, '0')).join('');
  }
  function markRowsChanged() {
    const form = $('panelForm');
    if (form.elements.attested) form.elements.attested.checked = false;
    form.dataset.unsaved = '1';
  }
  const reviewGroup = (key, label, values) => `<section><div class="panel-head"><h3>${label}</h3>${btn('addRow', '＋ 新增一行', key, 'mini')}</div>
 <div id="rows-${key}">${values.map((r) => reviewRow(key, r)).join('')}</div></section>`;
  const reviewRows = (f, k) =>
    [...f.querySelectorAll('[data-row="' + k + '"]')].map((row) =>
      Object.fromEntries([...row.querySelectorAll('input,select')].map((o) => [o.name, o.value.trim()])),
    );
  const attachmentFields = (d, sandbox = false, sketchGeometry = null, fromSandbox = false) => `<section class="stack compact"><h3>${sandbox ? '推演图纸与波形' : '同版图纸与验证波形'}</h3>
 ${sketchGeometry ? check('adoptSketchGeometry', fromSandbox ? '已复核沙盒图纸与验证波形，采纳为候选附件' : '已复核随单附带的微调图纸与独立验证波形，一并采纳为本版候选附件', false) +
   '<p class="notice-text">采纳后，新上传的 JSON 替换整组附件，新 CSV 仅替换波形。</p>' : ''}
 <div class="inputline"><label class="form-group"><span>原理图 / 版图 · JSON</span><input type="file" name="geometryFile" accept=".json"></label>
 <label class="form-group"><span>波形 · UTF-8 CSV</span><input type="file" name="waveFile" accept=".csv"></label></div>
 <p class="notice-text">可选，每份最多 8 MiB。图纸使用 aw.design.geometry.v1。CSV 首列如 time [us]，其余 1–8 列如 VOUT [V]。本轮 CSV 临时副本的释放状态以回执为准，原文件保留。</p>
 ${!d.geometry ? '' : sandbox ? check('keepDrawings', '保留已有附件。新 JSON 替换整组附件，新 CSV 仅替换波形。取消勾选可移除旧附件。', true) : check('keepDrawings', '复核过上一版附件，沿用其未替换的图纸和波形。新 JSON 替换整组附件，新 CSV 替换波形。', false) + note('上一版有附件。不沿用时请提供新附件或明确移除。', true) + check('removeDrawings', '本版明确移除旧附件。')}
 <div id="waveReceipt" role="status"></div></section>`;
  async function readGeometry(fd, f, d, sandbox = false, sketchGeometry = null) {
    const keep = fd.has('keepDrawings'),
      remove = sandbox ? !keep : fd.has('removeDrawings');
    if (keep && remove) throw Error('沿用与移除旧附件只能选择一项。');
    let geometry = fd.has('adoptSketchGeometry') ? sketchGeometry : keep ? d.geometry : null;
    const { geometry: uploaded, ...source } = await window.CoreReview.readAttachments(f);
    if (uploaded) geometry = uploaded;
    if (d.geometry && !geometry && !remove) throw Error('请说明旧版附件的处理方式。');
    const csv = await readLocal(f.elements.waveFile, 'csv');
    if (!boundToProject(f) || !$('panel').open) return;
    let released = '';
    if (csv !== null) {
      const res = await mutation({ action: 'wave', text: csv }, (f.dataset.waveId ||= uid()));
      if (!boundToProject(f) || !$('panel').open) return;
      const wave = res.wave;
      geometry = { ...(geometry || { schema: 'aw.design.geometry.v1' }), wave };
      const freed = res.receipt?.state === 'sealed' && Number(res.receipt?.releasedBytes) > 0;
      released = freed
        ? `归纳 ${wave.count} 点为 ${wave.t.length} 点，已释放临时副本 ${bytes(res.receipt.releasedBytes)}。`
        : `波形已归纳，临时副本状态：${res.receipt?.state || '未知'}（${wave.count} 点归纳为 ${wave.t.length} 点）。`;
      $('waveReceipt').innerHTML = note(released + (res.receipt?.id ? ' 留证编号 ' + res.receipt.id : ''), !freed);
    }
    return { geometry, source, reused: keep && !uploaded && d.geometry, waveReplaced: csv !== null, released };
  }
  async function checkSandboxVersion(s) {
    const latest = await get('reviews');
    const item = (latest.sandboxes || []).find((x) => x.id === s.id);
    if (!item || item.rev !== s.rev || item.sha !== s.sha) throw Error('沙盒稿已在其他窗口修改或删除，请刷新后重新核对。');
  }
  const hasParameters = (p) => Boolean(p && (Array.isArray(p) ? p.length : Object.keys(p).length));
  async function forkToSandbox(m) {
    if (!m) throw Error('找不到要派生的图纸，请刷新后重试。');
    if (!Object.hasOwn(m, 'geometry')) {
      const current = guardUI(true);
      const detail = await get('review', { id: m.id });
      if (!current()) return;
      if (referenceKey(detail) !== referenceKey(m)) throw Error('材料已变化，请刷新后再派生。');
      m = detail;
    }
    if (m.projectId && m.projectId !== project()) throw Error(projectHint);
    sandboxEditor({
      domain: m.domain || 'circuit',
      subject: m.subject,
      title: short(m.title + ' · 本机微调与独立验证', 160, 160, ''),
      summary: '基于 ' + m.subject + (m.major ? ' V' + m.major : '') + ' r' + m.rev + ' 开展本机独立验证与参数微调。',
      baseHash: m.sha, basisSha: m.sha,
      parameters: m.parameters,
      changes: (m.changes || []).map(({ name, after, unit }) => ({ name, before: after, after, unit, why: '' })),
      checks: (m.checks || []).map(({ name }) => ({ name, status: 'unverified', detail: '' })),
      geometry: m.geometry,
      localSource: m.origin === 'peer' ? {} : m.localSource,
    });
  }
  function sandboxEditor(s = {}, join = null) {
    if (projectReadOnly()) return tell(readOnlyHint);
    const pid = project(), src = join || s;
    const body = note(pmic ? '沙盒稿保存在本机。核实后可起草候选版，也可随协同需求发送示意副本。' :
      '本机稿仅在此设备保存。确认验证结果与微调方案后，可随协同需求同步给负责人审批。') +
      (s.baseHash ? note('派生基线 ' + s.baseHash.slice(0, 12) + ' · 上传新 CSV 后可与基线中同名、同单位的波形叠加对照。') : '') +
      (src.sourceJob ? note('带入 ' + src.sourceJob + ' · V' + src.sourceRev + ' 的交付文字，请独立核实推演依据。', true) : '') +
      '<label class="form-group"><span>推演职责域</span><select name="domain" required>' +
      Object.entries(sandboxDomains()).map(([k, label]) => option(k, label, s.domain)).join('') + '</select></label>' +
      '<div class="inputline">' + field('对象 · 逻辑名，不填路径', 'subject', s.subject || '', 80, '如 带隙基准', 0, true) +
      field('推演名称', 'title', src.title || '', 160, '如 镜像支路共心布局', 0, true) + '</div>' +
      field('推演方案与设计理由', 'summary', src.summary || '', 6000, '写明预期效果、接口影响与待验证事项。', 4, true) +
      (pmic && s.verdictRefParams?.length ? `<div class="row hint" data-verdict-ref>
        <span>当前选择的是备选方案。胜出方案的 ${s.verdictRefParams.length} 条参数尚未带入，请逐项核对适用性。</span>
        ${btn('applyVerdictRefParams', '带入胜出方案裁决参数作对照基线', '', 'mini secondary')}</div>` : '') +
      reviewGroup('changes', '参数与变更 · 请写明单位', s.changes || []) +
      reviewGroup('checks', '本机独立验证记录 · 后仿 / 前仿 / DRC / LVS 实测', s.checks ?? join?.checks ?? []) +
      attachmentFields(s, true);
    const form = modal('本机独立验证与微调 · 沙盒稿', body, '保存到本机沙盒', async (fd, f) => {
      if (pid !== project()) throw Error('项目已变，请重新提交。');
      const proposal = {
        domain: fd.get('domain'), subject: fd.get('subject'), title: fd.get('title'), summary: fd.get('summary'),
        changes: reviewRows(f, 'changes'),
      };
      const checks = reviewRows(f, 'checks');
      if (s.id) Object.assign(proposal, { id: s.id, rev: s.rev, sha: s.sha, note: s.note });
      if (s.id || checks.length) proposal.checks = checks;
      if (s.id || s.basisSha) proposal.basisSha = s.basisSha;
      if (s.id || s.baseHash) proposal.baseHash = s.baseHash;
      const parameters = src.parameters ?? s.parameters;
      if (parameters != null) proposal.parameters = parameters;
      if (src.sourceJob) Object.assign(proposal, {
        sourceJob: src.sourceJob, sourceRev: src.sourceRev, sourceHash: src.sourceHash,
      });
      const files = await readGeometry(fd, f, s, true);
      if (!files || pid !== project()) return;
      if (files.geometry) proposal.geometry = files.geometry;
      Object.assign(proposal, files.source);
      if (s.id) await checkSandboxVersion(s);
      if (pid !== project() || !boundToProject(f) || !$('panel').open) return;
      if (!confirmDraftExit()) return;
      const command = pmic ? { action: 'saveSandbox', sketch: proposal } : { action: 'stageSandbox', proposal };
      const result = await mutation(command, (f.dataset.rid ||= uid()));
      if (pid !== project() || !f.isConnected) return;
      close();
      leaveReview();
      page = 'review';
      if (!(await refresh(pid, true))) return;
      await openReview(result.id);
      toast('沙盒稿已保存在本机。' + files.released);
    }, true, { stepId: join?.sourceJob, quoteTarget: 'summary' });
    if (pmic && s.verdictRefParams?.length) {
      const banner = form.querySelector('[data-verdict-ref]');
      banner.querySelector('[data-do=applyVerdictRefParams]').onclick = (ev) => {
        ev.stopPropagation();
        const current = reviewRows(form, 'changes');
        const key = (name) => name.normalize('NFKC').trim().toLowerCase();
        const existing = new Set(current.map((row) => key(row.name)));
        const rows = s.verdictRefParams.filter((p) => !existing.has(key(p.name)));
        if (current.length + rows.length > 128) return tell('带入后参数将超过 128 行，请先整理已有变更。');
        form.querySelector('#rows-changes').insertAdjacentHTML('beforeend', rows.map((p) => reviewRow('changes', {
          ...p, before: p.before || '待核', why: '胜出方案裁决建议值，请核对是否适用于所选方案。',
        })).join(''));
        banner.remove();
        if (rows.length) markRowsChanged();
      };
    }
    // A waveform-only fork can retain unchanged parameters and pending checks without inventing evidence.
    if (s.baseHash || s.basisSha) {
      for (const row of form.querySelectorAll('[data-row]')) {
        const input = (name) => row.querySelector('[name=' + name + ']');
        row.oninput = () => {
          if (row.dataset.row === 'checks') input('detail').required = input('status').value !== 'unverified';
          else input('why').required = input('before').value !== input('after').value;
        };
        row.oninput();
      }
    }
    window.CoreReview.bindAttachments(form, s, readLocal);
  }
  function proposalEditor(d = {}, join = null) {
    if (state.collab?.enabled && !team.domains(state.collab).length)
      throw Error('请先认领或接手职责域，也可以先存入本机跨模块沙盒。');
    if (d.id && !team.writable(d)) throw Error('图纸归属其他负责人，请发起协同需求。');
    const editing = !!d.id && d.state !== 'approved',
      fromBase = d.state === 'approved',
      pid = project();
    const restore = fromBase && !d.isCurrent;
    const base = restore ? d.currentHash : fromBase ? d.sha : d.baseHash || '';
    const fromSandbox = pmic && join?.sandbox,
      src = join || d,
      last = d.feedback?.at(-1);
    const domainChoices = d.domain ? [d.domain] : (fromSandbox?.domain ? [fromSandbox.domain] : team.domains(state.collab));
    const selectedDomain = d.domain || fromSandbox?.domain || domainChoices[0] || '';
    const changes = join?.changes || (restore
      ? []
      : fromBase
        ? d.changes.map(({ name, after, unit }) => ({ name, before: after, after, unit, why: '' }))
        : d.changes || []);
    const body = `${last ? clamp('上一条意见 · ' + last.note, 'feedback:' + d.id + ':' + d.rev, 5, 'div', 'hint attn wrap') : ''}
 ${restore ? note('正在使用历史版 V' + d.major + ' 的材料提议恢复。新候选基于当前接收版，旧检查重置为待核，需重审。工程库不变。', true) : ''}
 ${join && editing ? note('本次将用新工作号替代原来源，保存来源编号和摘要。请逐项核实证据与新任务相符。', true) : ''}
 ${note(editing ? '修订 r' + d.rev + '。这次提交替换原候选内容，已接收版本不受影响。' : fromBase ? '以已接收的 ' + base.slice(0, 12) + ' 为基线提出新候选。请重新核实变更和验证，旧版检查不会自动通过。' : '候选仅写入本机审阅区。同一对象已有版本时，请从原版进入修订。')}
 ${src.sourceJob ? note('已绑定 ' + src.sourceJob + ' · V' + src.sourceRev + ' · ' + src.sourceHash.slice(0, 16) + '。来源换版后需重新提报。') : ''}
 ${state.collab?.enabled || fromSandbox ? '<label class="form-group"><span>职责域 · 首版确定后锁定</span><select name="domain">' +
   domainChoices.map((k) => option(k, sandboxDomains()[k], selectedDomain)).join('') + '</select></label>' : ''}
 <div class="inputline">${field('对象 · 逻辑名，不填路径', 'subject', d.subject || '', 80, '如 偏置单元 A', 0, true)}${field('本版名称', 'title', src.title || d.title || '', 160, '简述优化目的', 0, true)}</div>
 ${field('本版方案与设计理由', 'summary', src.summary || d.summary || '', 6000, '标出修改对象、取舍依据、预期影响和已知风险。', 5, true)}
 ${fromSandbox ? note('已带入本机沙盒稿 r' + fromSandbox.rev + ' 的参数及 ' + join.checks.length + ' 条验证记录。请核对本机标注和附件，提交后仍需审阅。', true) :
   join?.changes ? note('已带入随单示意的标题、摘要、参数及 ' + join.checks.length + ' 条验证记录。请逐项复核，示意附件不会自动成为正式材料。', true) :
   fromBase && changes.length ? note('已用 V' + d.major + ' 的确认值预填原值与新值。请改写变化项并注明理由，可移除不申报的行。') : ''}
 ${reviewGroup('changes', '参数与变更 · 请写明单位', changes)}
 ${reviewGroup('checks', pmic ? '验证记录 · 标明推导、仿真或实测工况' : '验证记录 · 不能用预测替代实测', join ? join.checks : fromBase ? d.checks.map((v) => ({ name: v.name, status: 'unverified' })) : d.checks || [])}
 ${attachmentFields(d, false, join?.sketchGeometry, fromSandbox)}
 ${field('补充说明', 'note', restore ? '提议恢复 V' + d.major + ' 材料 · SHA-256 ' + d.sha : d.note || '', 4000, '记录结果来源、修订理由和局限', 2)}
 ${pmic ? '' : check('attested', '已核对附件所属版本，明确区分实测、估计和缺失证据。提交后进入待审阅。')}`;
    const fm = modal(
      editing ? '修订候选材料' : fromBase ? '从接收版开始优化' : '提交候选材料',
      body,
      editing ? '重提审阅' : '生成审阅网页',
      async (fd, f) => {
        if (pid !== project()) throw Error('项目已变，请重新提交。');
        if (!pmic && !fd.has('attested')) throw Error('请核对这次提交的证据范围。');
        const proposal = {
          subject: fd.get('subject'),
          title: fd.get('title'),
          summary: fd.get('summary'),
          note: fd.get('note'),
          changes: reviewRows(f, 'changes'),
          checks: reviewRows(f, 'checks'),
          baseHash: base,
          sourceJob: src.sourceJob || '',
          sourceRev: src.sourceRev || 0,
          sourceHash: src.sourceHash || '',
        };
        if (fd.has('domain')) proposal.domain = fd.get('domain');
        const parameters = join?.parameters ?? d.parameters;
        if (parameters != null) proposal.parameters = parameters;
        if (editing) {
          Object.assign(proposal, { id: d.id, rev: d.rev });
          if (join && d.sourceJob !== join.sourceJob) proposal.replaceSourceHash = d.sha;
        }
        if (fromSandbox) await checkSandboxVersion(fromSandbox);
        const files = await readGeometry(fd, f, d, false, join?.sketchGeometry);
        if (!files || pid !== project() || !boundToProject(f) || !$('panel').open) return;
        const { geometry, reused, waveReplaced, released } = files;
        if (geometry) proposal.geometry = geometry;
        Object.assign(proposal, files.source);
        if (reused) {
          const tag = '【沿用附件】';
          const label =
            tag +
            (waveReplaced ? '本轮更换了波形，沿用未替换图纸。' : '本轮沿用先前附件，未提交替代文件。') +
            ' 来源 V' +
            d.major +
            ' r' +
            d.rev +
            ' · ' +
            d.sha;
          const original = proposal.note
            .split('\n')
            .filter((x) => !x.startsWith(tag))
            .join('\n');
          proposal.note = label + (original ? '\n' + original : '');
          if (proposal.note.length > 4000) throw Error('保留附件追溯信息后，补充说明过长，请缩短。');
        } else if (d.geometry && proposal.note.startsWith('【沿用附件】')) {
          proposal.note = proposal.note.split('\n').slice(1).join('\n');
        }
        if (!confirmDraftExit()) return;
        const result = await mutation({ action: 'stage', proposal }, (f.dataset.rid ||= uid()));
        close();
        leaveReview();
        page = 'review';
        if (!(await refresh(pid, true))) return;
        await openReview(result.id);
        toast('候选材料 r' + result.rev + ' 已提交。' + released);
      },
      true, { stepId: join?.sourceJob, quoteTarget: 'summary' },
    );
    if (d.id) fm.elements.subject.readOnly = true;
    if (restore && d.geometry) fm.elements.keepDrawings.checked = true;
    window.CoreReview.bindAttachments(fm, d, readLocal, fromSandbox ? fromSandbox.localSource || {} : null);
    fm.oninput = (ev) => {
      if (fm.elements.attested && ev.target.name !== 'attested') fm.elements.attested.checked = false;
      if (!ev.target.checked || (!fromSandbox && !(join?.sketchGeometry && d.geometry))) return;
      const choices = ['adoptSketchGeometry', 'keepDrawings', 'removeDrawings'];
      if (!choices.includes(ev.target.name)) return;
      for (const name of choices) {
        if (name === ev.target.name || !fm.elements[name]) continue;
        if (fromSandbox || name === 'adoptSketchGeometry' || ev.target.name === 'adoptSketchGeometry')
          fm.elements[name].checked = false;
      }
    };
  }
  const subjectKey = (item) => item.subjectKey ?? item.subject.normalize('NFKC').trim().toLowerCase();
  const hasPending = (items, item) =>
    items.some((x) => x.state !== 'approved' && subjectKey(x) === subjectKey(item));
  async function jobReview(job, receipt, sandbox = false) {
    const current = guardUI(true),
      r = state.runs.find((row) => row.steps.some((v) => v.id === job));
    if (!r) throw Error('找不到这次工作。');
    const data = await get('run', { id: r.id }),
      step = data.steps.find((x) => x.id === job);
    if (!current()) return;
    const result = step?.history.filter((x) => x.kind === 'result').at(-1);
    if (
      !result ||
      data.stale ||
      receipt.sha !== step.resultHash ||
      Number(receipt.rev) !== result.version
    )
      throw Error('工作结果已变，请先核对来源。');
    const bound = {
      sourceJob: job,
      sourceRev: result.version,
      sourceHash: await shaText(result.text),
      title: short(data.task, 150, 159),
      summary:
        result.text.length > 6000
          ? short(result.text, 5940, 5940, '\n（摘录，完整交付见来源工作卡。）')
          : result.text,
      checks: pmic ? sandboxChecks(result) : [
        ...(result.checks || []).map((c) => ({
          name: c.label,
          status: c.status === 'pass' ? 'passed' : 'failed',
          detail: c.message + (c.unit ? ' · ' + c.unit : ''),
        })),
        {
          name: '验证边界',
          status: 'unverified',
          detail: pmic ? '当前为理论推导与算式复核，待补充仿真或实测波形核对。' : 'AI 文字结果不代表实际工程验证，需独立证据。',
        },
      ],
    };
    if (!current()) return;
    if (sandbox) {
      return sandboxEditor({ domain: sandboxDomain(step.worker) }, bound);
    }
    const latest = await get('reviews');
    if (!current()) return;
    acceptReviews(latest);
    const existing = latest.items.filter(
      (x) => team.writable(x) && (x.state !== 'approved' || (x.isCurrent && !hasPending(latest.items, x))),
    );
    if (!existing.length) return proposalEditor({}, bound);
    const linked = existing.find((v) => referenceKey(v) === step.coreBasis);
    if (linked) {
      const original = await get('review', { id: linked.id });
      if (!current()) return;
      if (referenceKey(original) !== step.coreBasis) throw Error('本轮输入材料已变化，请核对版本。');
      return proposalEditor(original, bound);
    }
    modal(
      '将工作成果提报审阅',
      note(job + ' V' + result.version + ' · 新提案使用本版来源。接续已有对象时请重新核对附件和验证项。') +
        '<label class="form-group"><span>关联对象</span><select name="target">' +
        option('', '新对象', '') +
        existing.map((x) => option(x.id, x.subject + ' · ' + labels[x.state] + ' r' + x.rev)).join('') +
        '</select></label>',
      '继续填写',
      async (fd) => {
        const stillOpen = guardUI(), id = fd.get('target'),
          prev = id ? await get('review', { id }) : {};
        if (!stillOpen()) return;
        proposalEditor(prev, bound);
      },
      false, { stepId: job },
    );
  }
  const drawerHasDraft = () => !!drawer?.instance?.hasDraft?.();
  const confirmSourceDiscard = () => confirm('放弃尚未保存的本机原始文件位置标注？');
  function flushFlowPendingRender() {
    if (pointerDownActive || document.activeElement?.closest('#flowForm')) return;
    if (pendingRender && page === 'flow' && !drawer && !viewing && boundToProject($('flowForm')) &&
        !ingestingOrCreating() && !$('draftPlanBtn')?.disabled && !$('preview')?.disabled &&
        !planDraft.doc?.saving && !$('panel')?.open) {
      const open = [...$('flowForm').querySelectorAll('details')].map((el) => el.open);
      rememberTask();
      render();
      $('flowForm')?.querySelectorAll('details').forEach((el, i) => {
        if (i < open.length) el.open = open[i];
      });
    }
  }
  function closeDrawer(restore = true, confirmed = false) {
    if (!drawer) return true;
    if (!confirmed && drawerHasDraft() && !confirmSourceDiscard()) return false;
    drawerEpoch++;
    const { el, host, instance, trigger, controller } = drawer;
    drawer = null;
    controller?.abort();
    if (el.contains(document.activeElement)) document.activeElement.blur();
    el.inert = true;
    el.classList.remove('open');
    el.setAttribute('aria-hidden', 'true');
    $('drawerBackdrop').hidden = true;
    document.body.classList.remove('drawer-open');
    $('workspaceBody').inert = false;
    try {
      instance?.destroy?.();
    } finally {
      host.replaceChildren();
      if (restore) {
        // A poll or a verified card can replace the output row while the drawer is open.
        const scope = trigger?.closest('[id]')?.id;
        if (pendingRender && !isWriting()) render();
        else flushFlowPendingRender();
        let target = trigger;
        if (!target?.isConnected && scope && $(scope)) {
          const controls = $(scope).querySelectorAll('[data-do]');
          target = [...controls].find((el) => ['do', 'key', 'index'].every((k) => el.dataset[k] === trigger.dataset[k]));
        }
        (target?.getClientRects().length ? target : $('content')).focus({ preventScroll: true });
      }
    }
    return true;
  }
  function beginDrawer(id) {
    const origin = document.body.classList.contains('sideOpen') ? $('menuButton') : document.activeElement;
    const trigger = drawer && !$('workspaceMenu').contains(origin) ? drawer.trigger : origin;
    if (!closeDrawer(false)) return null;
    drawerEpoch++;
    setMenu(false);
    const el = $(id), host = el.querySelector('.drawer-host'), closeButton = el.querySelector('.drawer-close');
    const active = { el, host, trigger, closeButton };
    drawer = active;
    $('workspaceBody').inert = true;
    $('drawerBackdrop').hidden = false;
    document.body.classList.add('drawer-open');
    el.inert = false;
    el.classList.add('open');
    el.setAttribute('aria-hidden', 'false');
    closeButton.dataset.do = 'closeDrawer';
    closeButton.hidden = false;
    closeButton.focus({ preventScroll: true });
    host.scrollTop = 0;
    return active;
  }
  function mountDrawer(active, instance) {
    if (drawer !== active) return instance?.destroy?.();
    active.instance = instance;
    const close = active.host.querySelector('[data-do=closeDrawer]');
    if (!close) return;
    if (document.activeElement === active.closeButton) close.focus({ preventScroll: true });
    active.closeButton.hidden = true;
    delete active.closeButton.dataset.do;
  }
  function drawerAction(active, fn) {
    return async (...args) => {
      if (drawer !== active) return;
      try {
        await fn(...args);
      } catch (e) {
        if (drawer === active) tell(e.message);
      }
    };
  }
  function knowledgeMaterials(r, focus) {
    const related = relatedDrawings(r);
    const pinned = card(focus)?.reviewId || focus;
    const items = reviewData.items.filter((d) => d.id === pinned);
    const current = related.filter((d) => d.state !== 'approved' || d.isCurrent);
    const selection = [...new Set([...items, ...current])];
    if (selection.length) return selection;
    // Without a drawing pin, present the newest candidate or baseline, not the whole geometry archive.
    const fallback = reviewData.items.find((d) => d.state === 'proposed') || reviewData.items.find((d) => d.isCurrent);
    return fallback ? [fallback] : [];
  }
  function openKnowledge({ view = pmic ? 'evolution' : 'layers', lens = 'current', focus, runId, materials = [] } = {}) {
    if (!project()) return newProject();
    const active = beginDrawer('knowledgeDrawer');
    if (!active) return;
    if (pmic) {
      view = 'evolution';
      active.el.setAttribute('aria-label', '依据与变更影响');
    }
    const { host } = active;
    let r = run(runId) || currentRun();
    if (!window.CoreKnowledge?.open) {
      host.innerHTML = '<p class="drawer-message">知识视图暂未加载。可在知识库查看卡片与版本。</p>' +
        btn('nav', '打开知识库', 'memory', 'drawer-action');
      return;
    }
    const inspect = (id, position) => {
      const root = host.querySelector('.ck-root');
      const snapshot = {
        view: root?.dataset.view || host.querySelector('[data-ck-view][aria-selected=true]')?.dataset.ckView || view,
        lens: root?.dataset.lens || host.querySelector('[data-ck-lens][aria-pressed=true]')?.dataset.ckLens || lens,
        focus: root?.dataset.focus || host.querySelector('[data-id][aria-pressed=true]')?.dataset.id || focus,
        runId: r?.id, materials: active.materials,
      };
      return openInspector(id, position, { back: () => openKnowledge(snapshot) });
    };
    const details = new Map(materials.map((d) => [referenceKey(d), d]));
    active.controller = new AbortController();
    const loading = new Set();
    let wanted, queue;
    function collectMaterials() {
      active.materials = [];
      for (const [key, item] of wanted) {
        const detail = details.get(key);
        if (!detail) continue;
        // Currentness can change without changing the stored revision or its hash.
        active.materials.push({ ...detail, isCurrent: item.isCurrent ?? detail.isCurrent,
          sourceCurrent: item.sourceCurrent ?? detail.sourceCurrent });
      }
    }
    function plan(recheckSources = false) {
      r = run(runId) || currentRun();
      const pinned = host.querySelector('.ck-root')?.dataset.focus || focus;
      wanted = new Map(knowledgeMaterials(r, pinned).map((d) => [referenceKey(d), d]));
      for (const key of details.keys()) if (!wanted.has(key)) details.delete(key);
      queue = [...wanted].filter(([key, item]) => !loading.has(key) && (!details.has(key) ||
        (recheckSources && item.sourceJob && item.sourceCurrent === undefined))).reverse();
      collectMaterials();
    }
    plan();
    const callbacks = {
      onCard: drawerAction(active, (id) => openCard(id)),
      onAbsorb: drawerAction(active, (id) => showCard(id, 'absorb')),
      onPromote: projectReadOnly() ? undefined : drawerAction(active, (id) => showCard(id, 'promote')),
      onRun: drawerAction(active, (id) => openRun(id)),
      onInspect: drawerAction(active, inspect),
      onVerify: projectReadOnly() ? undefined : drawerAction(active, (id) => showCard(id, true)),
      onClose: drawerAction(active, () => closeDrawer()),
    };
    const update = () => ({
      cards: state.cards, runs: state.runs, demands: state.collab?.demands || [], project: state.project,
      materials: active.materials, reviewData, focusRunId: r?.id,
    });
    try {
      const instance = window.CoreKnowledge.open(host, { ...update(), view, lens, canAbsorb, ...callbacks });
      mountDrawer(active, instance);
      if (focus) instance.focus(focus);
      // Rebuild only the waiting queue on a poll. Outstanding slots stay reserved until they settle.
      async function load(key, item) {
        loading.add(key);
        try {
          const signal = anySignal([active.controller.signal, AbortSignal.timeout(30000)]);
          const detail = await api({ read: 'review', project: project(), id: item.id }, undefined, false, signal);
          if (drawer === active && wanted.has(key) && referenceKey(detail) === key) details.set(key, detail);
        } catch {
          // Report missing details once, after all four workers drain the current queue.
          details.delete(key);
        } finally {
          loading.delete(key);
        }
        if (drawer !== active || sessionExpired) return;
        if (queue.length) return pump();
        if (loading.size) return;
        collectMaterials();
        instance.update(update());
        if (details.size < wanted.size) tell('部分图纸版本已变化或无法读取，请刷新后再试。');
      }
      function pump() {
        while (queue.length && loading.size < 4 && drawer === active) {
          load(...queue.pop()).catch((e) => { if (drawer === active) tell(e.message); });
        }
      }
      active.refresh = (recheckSources) => {
        plan(recheckSources);
        instance.update(update());
        pump();
      };
      pump();
    } catch (e) {
      closeDrawer();
      return tell(e.message);
    }
  }
  async function loadBase(d) {
    const sha = d.baseHash || d.basisSha || d.comparison?.baseSha;
    const id = d.comparison?.baseId || (sha && reviewData.items.find((m) => m.sha === sha)?.id);
    if (!id) return null;
    const base = await get('review', { id });
    // Only a local sandbox can be derived from a candidate instead of an approved version.
    if (base.id !== id || base.projectId !== d.projectId || (d.state !== 'sandbox' && base.state !== 'approved') ||
      (sha && base.sha !== sha) || (d.comparison?.baseSha && base.sha !== d.comparison.baseSha))
      throw Error('基线与本版记录不符，请刷新后核对。');
    return base;
  }
  function localSourceUpdater(isCurrent) {
    if (projectReadOnly()) return;
    const epoch = projectEpoch;
    return async (record, localSource) => {
      if (epoch !== projectEpoch || !isCurrent() || (record.projectId && record.projectId !== project()))
        throw Error(projectHint);
      if (projectReadOnly() || record.origin === 'peer' || record.id === 'TEST') throw Error('此材料只读。');
      const { id, rev } = record;
      const result = await mutation({ action: 'updateLocalSource', id, rev, localSource,
        expectedLocalSource: record.localSource || {} });
      if (epoch !== projectEpoch || !isCurrent()) throw Error(projectHint);
      const list = id.startsWith('S-') ? reviewData.sandboxes : reviewData.items;
      const entry = list?.find((item) => item.id === id && item.rev === rev);
      if (entry && result.ok !== false) entry.localSource = result.localSource || localSource;
      return result;
    };
  }
  async function openInspector(reviewId, focus = null, { back } = {}) {
    const active = beginDrawer('inspector');
    if (!active) return;
    const { host } = active;
    const backToList = pmic && page === 'review' && !back;
    const backLabel = backToList ? '← 返回图纸列表' : '← 返回知识';
    if (backToList) back = () => closeDrawer();
    const onFull = async () => {
      if (drawer !== active || !closeDrawer()) return;
      const epoch = projectEpoch;
      try { await openReview(reviewId); }
      catch (e) { if (!stopped && epoch === projectEpoch) tell(e.message); }
    };
    const fallback = (text) => {
      host.innerHTML = `<p class="drawer-message">${h(text)}</p>`;
      for (const [label, action] of [[backLabel, back], ['打开完整审阅', window.CoreReview?.open && onFull]]) {
        if (!action) continue;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'drawer-action';
        button.textContent = label;
        button.onclick = action;
        host.append(button);
      }
    };
    if (!window.CoreReview?.inspect) return fallback('图纸对照暂未加载。');
    host.innerHTML = '<p class="drawer-message" role="status">正在读取两版材料…</p>';
    try {
      const current = await get('review', { id: reviewId });
      if (drawer !== active) return;
      const stillListed = () => {
        const item = reviewData.items.find((d) => d.id === reviewId) || reviewData.sandboxes?.find((d) => d.id === reviewId);
        return item && referenceKey(item) === referenceKey(current);
      };
      if (!stillListed()) throw Error('材料已变化，请刷新后打开最新版。');
      const base = await loadBase(current);
      if (drawer !== active) return;
      if (!stillListed())
        throw Error('读取基线时本版材料已更新，请重新打开。');
      host.replaceChildren();
      mountDrawer(active, window.CoreReview.inspect(host, {
        current, base, focus, onFull, backLabel,
        updateLocalSource: localSourceUpdater(() => drawer === active),
        onClose: drawerAction(active, () => closeDrawer()),
        onBack: back && drawerAction(active, back),
      }));
    } catch (e) {
      if (drawer === active) fallback(e.message || '无法读取图纸对照。');
    }
  }
  function leaveReview() {
    const restoreBar = pmic && !$('reviewPage').hidden;
    reviewSerial++;
    viewing?.destroy();
    viewing = null;
    viewedMaterial = null;
    $('reviewPage').replaceChildren();
    $('reviewPage').hidden = true;
    if (pmic) {
      $('content').hidden = false;
      document.body.classList.remove('pmic-review-wide');
      syncAssistant();
      if (restoreBar) bar();
    }
    $('shell').hidden = false;
    setMenu(false);
  }
  async function closeReview() {
    if (pmic && !confirmDraftExit()) return false;
    leaveReview();
    await refresh(project(), true);
  }
  function openSketch(sketch, demand) {
    reviewSerial++;
    showReview({ ...sketch, state: 'sketch', fromDomain: demand.fromDomain, ownerName: sketch.ownerName || demand.fromName },
      { close: closeReview, readOnly: true });
  }
  async function sandboxToProposal(id) {
    const current = guardUI(true);
    const listed = reviewData.sandboxes?.find((s) => s.id === id);
    const sketch = await get('review', { id });
    if (!current()) return;
    if (!listed || sketch.id !== id || sketch.state !== 'sandbox' ||
        listed.rev !== sketch.rev || listed.sha !== sketch.sha)
      throw Error('沙盒稿已变化，请重新打开最新版。');
    return adoptSketch(sketch);
  }
  function alignedSandboxChanges(sketch, original) {
    const rows = (parameters) => Array.isArray(parameters) ? parameters :
      Object.entries(parameters || {}).map(([name, value]) => ({ name, value }));
    const key = (p) => String(p.name ?? p.label ?? '').normalize('NFKC').trim().replace(/\s+/g, ' ').toLowerCase();
    const sourceRows = new Map(rows(sketch.parameters).map((p) => [key(p), p]));
    for (const edit of sketch.changes || []) {
      const id = key(edit);
      sourceRows.set(id, { ...sourceRows.get(id), ...edit });
    }
    const baseRows = hasParameters(original.parameters) ? rows(original.parameters) : (original.changes || []);
    const beforeByName = new Map(baseRows.map((p) => [key(p), p]));
    const changes = [];
    for (const [id, p] of sourceRows) {
      const name = p.name ?? p.label, base = beforeByName.get(id);
      const before = base?.after ?? base?.value ?? '基线未列出', after = p.after ?? p.value;
      const unit = p.unit ?? base?.unit ?? '';
      const unitChanged = base?.unit && base.unit !== unit;
      if (base && String(before) === String(after) && !unitChanged) continue;
      const beforeText = short(String(unitChanged ? before + ' ' + base.unit : before), 1000, 1000, '');
      changes.push({ name, before: beforeText, after, unit,
        why: p.why || '按当前基线对齐沙盒参数' });
    }
    return changes;
  }
  async function promoteSandboxToBaseline(id) {
    // The review pane treats an undefined return value as a completed approval.
    const block = (error) => { tell(error); return { ok: false, error }; };
    if (!pmic || state.collab?.enabled || projectReadOnly()) return block('仅可在可写的个人项目中直接晋升沙盒稿。');
    const pid = project(), epoch = projectEpoch, current = guardUI(true);
    const writable = () => !stopped && epoch === projectEpoch && pid === project() && !state.collab?.enabled && !projectReadOnly();
    const listed = viewedMaterial?.id === id ? viewedMaterial : reviewData.sandboxes?.find((s) => s.id === id);
    const sketch = await get('review', { id });
    if (!current()) return false;
    const checks = Array.isArray(sketch.checks) ? sketch.checks : [];
    async function prepareProposal() {
      const latest = await get('reviews');
      if (!writable()) throw Error(projectHint);
      const fresh = latest.sandboxes?.find((s) => s.id === id);
      if (sketch.id !== id || sketch.state !== 'sandbox' || !fresh || !listed ||
          [fresh, listed].some((s) => s.rev !== sketch.rev || s.sha !== sketch.sha))
        throw Error('沙盒稿已变化，请重新打开最新版。');
      if (checks.some((c) => c.status === 'failed')) throw Error('沙盒仍有未通过的验证，请修正后再晋升。');
      if (sketch.sourceCurrent === false || fresh.sourceCurrent === false)
        throw Error('沙盒来源工作已过期或存在未决缺陷，请核对来源后再晋升。');
      if (hasPending(latest.items, sketch)) throw Error('该对象已有待处理候选版，请先完成审阅或修订。');
      const base = latest.items.find((m) => m.state === 'approved' && m.isCurrent && subjectKey(m) === subjectKey(sketch));
      if (base?.domain && base.domain !== sketch.domain) throw Error('当前基线职责域不同，请核对沙盒稿的对象和职责域。');
      let changes = sketch.changes || [];
      if (base && base.sha !== sketch.baseHash && (hasParameters(sketch.parameters) || changes.length)) {
        const original = await get('review', { id: base.id });
        if (!original.isCurrent || referenceKey(original) !== referenceKey(base)) throw Error('基线已变化，请刷新后核对。');
        changes = alignedSandboxChanges(sketch, original);
      }
      return {
        domain: sketch.domain, subject: sketch.subject, title: sketch.title, summary: sketch.summary,
        baseHash: base?.sha || '', note: sketch.note || '', changes, checks,
        parameters: sketch.parameters, geometry: sketch.geometry, localSource: sketch.localSource || {},
        sourceJob: sketch.sourceJob || '', sourceRev: sketch.sourceRev || 0, sourceHash: sketch.sourceHash || '',
      };
    }
    async function promote(proposal, ackUnknown, note, active) {
      if (!active() || !writable()) throw Error(projectHint);
      const candidate = await mutation({ action: 'stage', proposal }, uid());
      if (!writable()) throw Error(projectHint);
      let approved;
      try {
        approved = await mutation({ action: 'decide', id: candidate.id, rev: candidate.rev, sha: candidate.sha,
          decision: 'approve', confirmed: true, ackUnknown, note }, uid());
      } finally {
        // A failed approval still leaves a real candidate in the review queue.
        if (writable()) await refresh(pid, true);
      }
      if (!active()) return;
      if (ackUnknown) close();
      if (viewedMaterial?.id === id) {
        leaveReview();
        page = 'review';
        render();
      }
      toast(['「' + sketch.subject + '」已晋升为当前模块设计基线。', approved.warning, approved.noteWarning].filter(Boolean).join(' '));
    }
    let proposal;
    try {
      proposal = await prepareProposal();
    } catch (e) {
      return current() ? block(e.message) : false;
    }
    if (!current() || !writable()) return false;
    if (sandboxFullyVerified(sketch)) return promote(proposal, false,
      '单人模式沙盒验证通过（共 ' + sketch.checks.length + ' 项全部通过），直接晋升为当前模块设计基线。', current);
    const passed = checks.filter((c) => c.status === 'passed');
    const unverified = checks.filter((c) => c.status !== 'passed');
    const arithmeticOnly = checks.length && !unverified.length;
    const body = `<p class="wrap"><b>${h(sketch.subject)}</b> · ${h(sketch.title)}</p>
      ${arithmeticOnly ? '<p>算式已复算，尚待补充仿真或实测验证。</p>' : checks.length ? `<p>验证待补 ${unverified.length} 项，已通过 ${passed.length} 项。</p>
        <ul>${unverified.map((c) => `<li class="wrap"><b>${h(c.name)}</b> · ${h(c.detail || '未填写详情')}</li>`).join('')}</ul>` :
        '<p>当前沙盒稿尚未录入任何独立验证记录（0 条）。</p>'}
      <label class="check"><input type="checkbox" name="ackUnverified" required><span>我已知悉上述未验证范围，确认先将本版材料作为当前模块设计基线接收（验证待补）</span></label>
      <label class="form-group"><span>补充备注（可选）</span><input type="text" name="engineerNote" maxlength="300" placeholder="说明暂未验证原因或计划补验条件"></label>
      <div class="buttonbar">${btn('switchSandboxToProposal', '改为仅起草工程候选版 →', sketch.id, 'secondary mini')}</div>`;
    return new Promise((resolve) => {
      const dialog = $('panel');
      let promoted = false;
      const form = modal('确认接收待补验沙盒为模块基线', body, '确认带待补验晋升基线', async (_, f) => {
        if (!f.elements.ackUnverified.checked) throw Error('请先勾选确认知悉未验证范围。');
        const active = guardUI(), extra = f.elements.engineerNote.value.trim();
        if (extra.includes('沙盒验证通过')) throw Error('存在未验证项或尚无验证记录，补充备注不可包含“沙盒验证通过”。');
        const note = arithmeticOnly ? '单人模式人工确认接收为模块设计基线（算式已复算，仿真或实测验证待补）。' : checks.length
          ? '单人模式人工确认接收为模块设计基线（材料已接收，含 ' + unverified.length + ' 项验证待补，已通过 ' + passed.length + ' 项）。'
          : '单人模式人工确认接收为模块设计基线（材料已接收，尚无独立验证记录，验证待补）。';
        const nextProposal = await prepareProposal();
        promoted = true;
        try {
          await promote(nextProposal, true, note + (extra ? ' 备注：' + extra : ''), active);
        } catch (err) {
          promoted = false;
          throw err;
        }
        resolve();
      });
      // The same dialog may already be showing a different form when its close event arrives.
      function onClose() {
        if (dialog.open && form === $('panelForm')) return;
        dialog.removeEventListener('close', onClose);
        if (!promoted) resolve({ cancelled: true });
      }
      dialog.addEventListener('close', onClose);
    });
  }
  async function adoptSketch(sketch, demand) {
    const fromSandbox = pmic && !demand && sketch.state === 'sandbox';
    if ((!fromSandbox || state.collab?.enabled) && !team.domains(state.collab).includes(sketch.domain))
      throw Error(fromSandbox ? '当前席位不负责该域，可向负责人发送沙盒示意稿与协同需求。' : '该职责域已移交，请核对团队席位。');
    const fields = {
      title: sketch.title, summary: sketch.summary, changes: sketch.changes || [],
      ...(fromSandbox ? {
        sandbox: sketch, sourceJob: sketch.sourceJob || '',
        sourceRev: sketch.sourceRev || 0, sourceHash: sketch.sourceHash || '',
      } : {}),
      checks: (sketch.checks || []).map((c) => ({
        name: c.name, status: c.status || 'unverified', detail: c.detail || '',
      })),
      sketchGeometry: sketch.geometry || null,
      ...(hasParameters(sketch.parameters) ? { parameters: sketch.parameters } : {}),
    };
    const current = guardUI();
    const latest = await get('reviews');
    if (!current()) return;
    acceptReviews(latest);
    if (fromSandbox && !latest.sandboxes?.some((s) => s.id === sketch.id && s.rev === sketch.rev && s.sha === sketch.sha))
      throw Error('沙盒稿已变化，请重新打开最新版。');
    const sketchKey = subjectKey(sketch);
    const target = demand?.resolvedMaterial || demand?.targetMaterial;
    const targetItem = target && reviewData.items.find((x) => x.id === target.id);
    const targetKey = targetItem ? subjectKey(targetItem) : (target?.subject ? subjectKey(target) : '');
    // A demand may still point to V1 after a newer version of the same subject was approved.
    const sameSubject = latest.items.filter((m) => subjectKey(m) === (targetKey || sketchKey));
    const pending = sameSubject.find((m) => m.state !== 'approved');
    if (pending)
      throw Error('「' + pending.subject + '」已有候选 r' + pending.rev + '，请先在工程审阅中处理该候选，再采纳示意稿。');
    const base = sameSubject.find((m) => (m.domain === sketch.domain || (fromSandbox && !m.domain)) && m.isCurrent && team.writable(m));
    if (fromSandbox && !base) {
      const lockedBase = sameSubject.find((m) => m.isCurrent);
      if (lockedBase && lockedBase.domain && lockedBase.domain !== sketch.domain)
        throw Error('「' + lockedBase.subject + '」已锁定为「' + (sandboxDomains()[lockedBase.domain] || lockedBase.domain) + '」职责域，请先将沙盒稿改为一致或另拟对象名。');
    }
    if (base) {
      const original = await get('review', { id: base.id });
      if (!current()) return;
      if (!original.isCurrent || referenceKey(original) !== referenceKey(base)) throw Error('本域基线已变化，请核对最新图纸。');
      if (fromSandbox && sketch.baseHash && sketch.baseHash !== original.sha &&
          (hasParameters(sketch.parameters) || sketch.changes?.length)) {
        fields.changes = alignedSandboxChanges(sketch, original);
        toast('基线已升至 V' + original.major + '，已自动按最新基线重新对齐参数差异。');
      }
      return proposalEditor(original, fields);
    }
    return proposalEditor({ domain: sketch.domain, subject: sketch.subject }, fields);
  }
  async function openReview(id, demand = null, anchor = null) {
    if (!window.CoreReview?.open) return tell('完整审阅暂未加载，请刷新后再试。');
    const pid = project(),
      epoch = projectEpoch,
      serial = ++reviewSerial,
      opening = guardUI(true),
      current = () => !stopped && serial === reviewSerial && epoch === projectEpoch;
    const d = await get('review', { id });
    if (!opening()) return;
    const local = id === 'TEST';
    const actions = {
      close: closeReview,
      loadBase: () => current() ? loadBase(d) : Promise.resolve(null),
      current: d.sourceCurrent !== false,
      download: () => downloadReviewPage(id, d, current),
    };
    if (!local) {
      const latest = await get('reviews');
      if (!opening()) return;
      const sandbox = id.startsWith('S-');
      const item = (sandbox ? latest.sandboxes || [] : latest.items).find((x) => x.id === id);
      if (!item || item.rev !== d.rev || item.sha !== d.sha || item.state !== d.state ||
          (!sandbox && item.isCurrent !== d.isCurrent) ||
          (item.sourceCurrent !== undefined && item.sourceCurrent !== d.sourceCurrent))
        throw Error('材料已更新，请刷新后重新审阅。');
      acceptReviews(latest);
      if (projectReadOnly()) return showReview(d, { ...actions, readOnly: true });
      actions.updateLocalSource = localSourceUpdater(current);
      if (sandbox) {
        const localActions = { close: closeReview, revise: () => sandboxEditor(d), loadBase: actions.loadBase,
          updateLocalSource: actions.updateLocalSource };
        if (pmic) localActions.promoteProposal = () => sandboxToProposal(id);
        if (pmic && !state.collab?.enabled) localActions.promoteBaseline = () => promoteSandboxToBaseline(id);
        if (team.canCoSync(d)) localActions.coSync = () => team.coSync(d);
        return showReview(d, localActions);
      }
      Object.assign(actions, team.reviewActions(d, demand, anchor));
      actions.forkSandbox = () => forkToSandbox(d);
      if (pmic) {
        const reviewText = (noteText) => {
          const last = d.feedback?.at(-1);
          const feedback = noteText || (last?.rev === d.rev && last?.sha === d.sha ? last?.note : '');
          return (feedback ? '审阅意见\n' + feedback + '\n\n' : '') + '材料摘要\n' + (d.summary || '');
        };
        actions.extractCard = (noteText) => {
          if (!confirmDraftExit('', { carryingReview: !!noteText })) return false;
          resetMemoryFilters('draft');
          libraryFilter = 'project';
          nav('memory', { reviewHandled: true });
          if (viewing || page !== 'memory') return false;
          cardEditor({
            origin: 'worker', kind: 'lesson', library: 'project',
            title: short(d.title || d.subject, 159, 159), body: reviewText(noteText),
            source: d.id + ' / r' + d.rev + ' / SHA-256 ' + d.sha,
          }, { reviewExtraction: true, carriedNote: !!noteText, warning: '请核对适用范围和证据，首次保存为项目待核草稿。' });
        };
        actions.reviseArch = async (noteText) => {
          const active = guardUI();
          const fresh = await get('review', { id });
          if (!active() || !current()) return false;
          if (referenceKey(fresh) !== referenceKey(d) || fresh.isCurrent !== d.isCurrent || fresh.sourceCurrent === false)
            throw Error('来源或版本已变化，请重新查看。');
          const t = defaultTask();
          t.deliveryTarget = 'architecture';
          if (d.state === 'proposed' || d.isCurrent) t.basis = referenceKey(d);
          const lead = '根据图纸「' + d.subject + '」' + id + ' / r' + d.rev + ' / SHA-256 ' + d.sha +
            ' 的审阅结果修订项目架构。\n';
          if (lead.length + noteText.length > 3880) throw Error('请先保留完整意见，再缩短到 3600 字以内。');
          t.task = short(lead + reviewText(noteText), 3940, 3940, '\n（材料为摘录，需回原版核对。）');
          t.accept = '说明受影响的模块职责、信号边界与验证条件，更新典型应用和芯片框图，未核事项单独列明。';
          return startFlow(t, { carryingReview: !!noteText });
        };
      }
      if (team.writable(d)) {
        if (d.state === 'proposed') {
          const requests = new Map();
          actions.decide = async (answer) => {
            const key = JSON.stringify(answer);
            if (!requests.has(key)) requests.set(key, uid());
            const result = await mutation(
              { action: 'decide', id, rev: d.rev, sha: d.sha, ...answer },
              requests.get(key),
            );
            if (!current()) return result;
            const msg = [
              answer.decision === 'approve' ? '本版材料已接收，未改动工程库。' : '已退回修订，意见已记录。',
              result.warning,
              result.noteWarning,
            ]
              .filter(Boolean)
              .join(' ');
            // Keep the previous (still proposed) list hidden until the decision is visible.
            if (await refresh(pid, true)) {
              leaveReview();
              page = 'review';
              render();
              toast(msg);
            }
            return result;
          };
        }
        const hasCandidate = hasPending(latest.items, item);
        if (d.sourceCurrent !== false && (d.state !== 'approved' || (d.isCurrent && !hasCandidate)))
          actions.revise = () => proposalEditor(d);
        if (d.state === 'approved' && !d.isCurrent && !hasCandidate && d.sourceCurrent !== false)
          actions.restore = () => proposalEditor(d);
        const continueReview = (d, noteText, returned = false) => {
          const t = defaultTask();
          if (pmic) Object.assign(t, pmicContextualSubtasks('subblock_opt', { moduleName: d.subject },
            d.domain === 'layout' ? 'layout' : 'circuit'), { deliveryTarget: 'cards' });
          if (d.state !== 'approved' || d.isCurrent) t.basis = referenceKey(d);
          const change = d.changes.map((c) => c.name + ' ' + c.before + ' → ' + c.after + ' ' + c.unit).join('，');
          const risks = d.checks
            .filter((c) => c.status !== 'passed')
            .map((c) => c.name + ' · ' + c.detail)
            .join('，');
          const lead =
            '根据材料 ' + d.subject + ' V' + d.major + ' · r' + d.rev + '（' + d.sha.slice(0, 12) + '）继续优化。';
          const handoff =
            lead +
            '\n工程师意见\n' +
            noteText +
            '\n本版方案\n' +
            d.summary +
            (!t.basis && change ? '\n本版参数\n' + change : '') +
            (!t.basis && risks ? '\n待核验项\n' + risks : '');
          if (lead.length + noteText.length > 3880) {
            if (!returned) throw Error('请将本轮意见缩短到 3600 字以内，完整意见可先留在审阅记录。');
            // The returned material is already pinned. Preserve even a full 4000-character review note.
            t.task = noteText;
          } else t.task = handoff.length > 4000
            ? short(handoff, 3930, 3930, '\n（材料为摘录，尚未携带完整附件。请先补齐本轮必要数据。）')
            : handoff;
          t.accept =
            '逐条回应工程师的优化意见，说明修改对象、前后数值、单位、依据和必要的复验。附件和原生工程未随文字发送，资料不足时列出缺口。';
          t.budget = Math.max(t.budget, recommendedTaskBudget(t, 6800));
          if (!startFlow(t, { carryingReview: true })) return false;
          toast('已带入意见和材料文字，尚未派工。图纸与波形文件未发送。');
        };
        actions.continueWith = async (noteText) => {
          const active = guardUI();
          const fresh = await get('review', { id });
          if (!active() || !current()) return false;
          if (fresh.sha !== d.sha || fresh.state !== d.state || fresh.sourceCurrent === false)
            throw Error('来源或版本已变化，请重新查看。');
          return continueReview(pmic ? fresh : d, noteText);
        };
        if (pmic && actions.decide && actions.continueWith) actions.returnAndContinue = async (noteText) => {
          if (!current()) return false;
          await mutation({ action: 'decide', id, rev: d.rev, sha: d.sha, decision: 'return',
            note: noteText, confirmed: true, ackUnknown: false }, uid());
          if (!current() || !(await refresh(pid, true)) || !current()) return false;
          leaveReview();
          page = 'review';
          render();
          const active = guardUI(true);
          const updated = await get('review', { id });
          if (!active()) return false;
          if (updated.id !== id || updated.rev !== d.rev || updated.sha !== d.sha ||
              updated.state !== 'returned' || updated.sourceCurrent === false)
            return tell('已退回，但材料或来源已变化，请重新打开核对后复验。');
          return continueReview(updated, noteText, true);
        };
      }
    }
    showReview(d, actions);
  }
  function reviewBreadcrumb(d) {
    const projectName = state.project?.name || '本机工作区', title = d.title || d.subject || '审阅材料';
    updatePolledHtml($('breadcrumb'), `<b title="${h(projectName)}">${h(projectName)}</b><span>/</span><span>图纸与验证</span>` +
      `<span>/</span><span class="pmic-review-title" title="${h(title)}">${h(title)}</span>`);
    const nav = $('nav'), selected = nav.querySelector('[aria-current]');
    if (selected?.dataset.key !== 'review') {
      selected?.removeAttribute('aria-current');
      nav.querySelector('[data-key="review"]')?.setAttribute('aria-current', 'page');
      delete nav._awSig;
    }
  }
  function showReview(d, actions) {
    if (!closeDrawer(false)) return;
    close();
    if (pmic) {
      setMenu(false);
      $('content').after($('reviewPage'));
      $('content').hidden = true;
      reviewBreadcrumb(d);
    } else $('shell').hidden = true;
    $('reviewPage').hidden = false;
    try {
      window.scrollTo(0, 0);
      viewing = window.CoreReview.open($('reviewPage'), d, { ...actions, editorModals: true });
      viewedMaterial = d;
      if (pmic) syncAssistant();
    } catch (e) {
      leaveReview();
      throw e;
    }
  }

  function acceptReviews(rd, recheckSource = false) {
    reviewData = rd;
    viewing?.refreshMaterial?.(rd);
    viewing?.refreshVerification?.();
    const view = viewing, d = viewedMaterial;
    if (!recheckSource || !d?.sourceJob || d.id === 'TEST' || d.state === 'sketch') return;
    const group = d.id.startsWith('S-') ? 'sandboxes' : 'items';
    const item = rd[group]?.find((m) => m.id === d.id);
    // Older listings carry the source job but only the detail resolves the pinned dependency chain.
    if (!item || item.sourceCurrent !== undefined || referenceKey(item) !== referenceKey(d)) return;
    get('review', { id: d.id }).then((fresh) => {
      if (viewing === view && !stopped) view.refreshMaterial?.({ [group]: [fresh] });
    }).catch((e) => { if (viewing === view) tell(e.message); });
  }

  let updating = 0,
    stopped = false,
    flowDirty = false;
  function rememberTask() {
    if (boundToProject($('flowForm')) && page === 'flow' && (!pmic || flowView === 'compose')) {
      // Distillation hides the demand and skill policies without changing the draft.
      taskDraft = { ...getSpec({ draft: true }), demandId: taskDraft?.demandId };
      if (pmic) {
        const f = $('flowForm');
        if (taskDraft.subtasks) taskDraft.subtasks = captureSubtaskSnapshot(f);
        planDraft.activeTierPreset = f._activeTierPreset;
        planDraft.subtasksEdited = f._subtasksEdited;
        planDraft.prevRdAssignment = f._prevRdAssignment;
      }
      planDraft.idea = $('roughIdea')?.value ?? planDraft.idea;
      planDraft.tweak = $('planTweak')?.value ?? planDraft.tweak;
    }
  }
  function hasFlowDraft() {
    return flowDirty || !!planDraft.idea?.trim() || !!planDraft.tweak?.trim();
  }
  const ingestingOrCreating = () => !!document.querySelector('[data-ingesting], #firstProject[data-busy]');
  function hasOtherDraft() {
    const fields = $('firstProject')?.elements;
    return ingestingOrCreating() || !!(fields?.name.value.trim() || fields?.goal.value.trim()) ||
      (pmic && !!fields?.targetPdkId?.value) ||
      !!draftText.trim() || hasFlowDraft() || choiceDrafts.size > 0 ||
      ($('panel').open && !!$('panelForm')?.dataset.unsaved);
  }
  function hasInputDraft() {
    return drawerHasDraft() || !!viewing?.hasDraft() || hasOtherDraft();
  }
  function hasDraft() {
    return activeBgImports.size > 0 || hasInputDraft() || (pmic && assistant?.hasDraft());
  }
  window.__awHasDraft = hasDraft;
  function resetMemoryFilters(status = 'all') {
    if (pmic) {
      pdkRegistryOpen = false;
      memPdkFilter = '';
      memRoleFilter = '';
      memModuleFilter = '';
    }
    search = '';
    kind = '';
    libraryFilter = pmic ? 'project' : 'all';
    filter = status;
    limit = 32;
  }
  function clearDrafts() {
    team.reset();
    comparisons.clear();
    focusRunId = '';
    inboxExpanded = false;
    choiceDrafts.clear();
    expandedText.clear();
    draftText = '';
    taskDraft = null;
    planDraft = {};
    flowDirty = false;
    advice = {};
    resetMemoryFilters();
    if (pmic) {
      selectedRunId = '';
      flowView = 'compose';
      resetArchiveExpansion();
      resetSpecFilters();
      selectedArchRev = '';
      archDraftCount = 0;
      specExpandExceptions.clear();
      expandAllSpecs = false;
      for (const deck of Object.values(memExpansion)) {
        deck.exceptions.clear();
        deck.all = false;
      }
      batchAudits.clear();
      filteredBatchIds.clear();
      pendingBatchSearch.clear();
      cockpitArchCache = null;
      cockpitTierFilter = '';
      stepRawSteps.clear();
      archSvgCache.clear();
      cockpitSignalFlowOpen = false;
    }
  }
  function clearProjectTimers(cancelUploads = true) {
    clearTimeout(suggestTimer);
    clearTimeout(timerSearch);
    clearTimeout(specSearchTimer);
    specSearchReq++;
    cardSearchReq++;
    if (cancelUploads) for (const task of attachedUploads) task.cancel();
    if (stopped) {
      for (const job of activeBgImports.values()) job.controller.abort();
      activeBgImports.clear();
      document.querySelectorAll('.doc-bg-status').forEach((notice) => notice.remove());
    }
  }
  // Confirm all inputs that this action will discard before changing either surface.
  function confirmDraftExit(extra = '', { reviewHandled = false, carryingReview = false, action = '继续' } = {}) {
    if (pmic && $('flowForm')?.inert && $('directDispatch')?.disabled) {
      toast($('flowForm').dataset.dispatched === '1' ? '本轮已受理，请刷新查看作业进度。' : '正在派工，请等本轮回执到达后再切换。');
      return false;
    }
    const source = drawerHasDraft() || (!reviewHandled && viewing?.hasSourceDraft?.());
    const review = !reviewHandled && !carryingReview && viewing?.hasReviewDraft?.();
    if (!extra && !review) return !source || confirmSourceDiscard();
    const drafts = [source && '本机文件位置标注', review && '审阅意见草稿', extra].filter(Boolean);
    return confirm('确认放弃尚未保存的' + drafts.join('、') + '并' + action + '？');
  }
  function canSwitch() {
    return confirmDraftExit(hasOtherDraft() ? '任务、随手记和答复' : '', { action: '切换项目' });
  }
  function syncAssistant() {
    document.body.dataset.reviewFullscreen = viewing ? '1' : '0';
    assistant?.sync(state, { page, projectId: project(), viewing: !!viewing });
  }
  function render() {
    try {
      renderPage();
      renderedEpoch = projectEpoch;
      renderFailed = pendingRender = false;
      if (pmic) syncAssistant();
    } catch (err) {
      renderFailed = pendingRender = true;
      throw err;
    }
  }
  function renderPage() {
    changeObserver?.disconnect();
    const c = $('content');
    bar();
    if (!project() && page !== 'team' && !inArchive()) {
      c.innerHTML = welcome();
      const form = $('firstProject');
      bindProject(form);
      countField(form.elements.name);
      initDocUpload(form);
      form.onsubmit = async (ev) => {
        ev.preventDefault();
        if (form.dataset.busy || (form.dataset.ingesting && !docIngestTasks.has(form))) return;
        if (!boundToProject(form)) return tell(projectHint);
        form.dataset.busy = '1';
        form.inert = true;
        const b = form.querySelector('button[type=submit]');
        b.disabled = true;
        try {
          await addProject(new FormData(form), form);
        } catch (e) {
          tell(e.message);
        } finally {
          b.disabled = false;
          form.inert = false;
          delete form.dataset.busy;
        }
      };
      return;
    }
    const targetArchRev = Number(selectedArchRev || state.architectures?.[0]?.rev || 0);
    if (pmic && page === 'arch' && renderedEpoch === projectEpoch &&
        targetArchRev && $('archPage')?.architecture?.rev === targetArchRev) {
      initArch();
      return;
    }
    const previousDiagram = pmic && page === 'home' ? captureArchDiagram($('moduleCoverageMap')) : undefined;
    c.innerHTML = { home: overview, ...(pmic ? { specs: specsPage, arch: archPage } : {}), flow: pmic ? flowWorkspace : flowPage, runs: runPage, memory: memoryPage, review: reviewsPage, team: team.page, archive: archivePage }[
      page
    ]();
    if (page === 'flow') {
      if (pmic) updatePolledHtml(c.querySelector('.flow-rail'), flowRail());
      if (pmic && flowView === 'run') {
        if (selectedRunId) $('flowReader').ready = openRun(selectedRunId, true);
      } else initFlow();
    }
    if (pmic && page === 'arch') initArch();
    if (inArchive()) initArchive();
    if (page === 'home') {
      renderInbox();
      renderWork(previousDiagram);
      initQuick();
    }
    if (pmic && page === 'specs') {
      const box = $('specLookup');
      box.oninput = () => {
        specSearch = box.value;
        specSearchReq++;
        pendingBatchSearch.add('specs');
        renderBatchTools('specs');
        specLimit = 32;
        clearTimeout(specSearchTimer);
        specSearchTimer = setTimeout(() => listSpecs().catch(searchError), 180);
      };
      listSpecs().catch(searchError);
    }
    if (page === 'memory') {
      if (inArchive()) return;
      const box = $('lookup');
      box.maxLength = 200;
      box.oninput = () => {
        search = box.value;
        if (pmic) {
          const key = 'memory:' + libraryFilter;
          cardSearchReq++;
          pendingBatchSearch.add(key);
          renderBatchTools(key);
        }
        limit = 32;
        clearTimeout(timerSearch);
        timerSearch = setTimeout(() => listCards().catch(searchError), 180);
      };
      if (!pmic) $('kindSel').onchange = () => {
        kind = $('kindSel').value;
        limit = 32;
        listCards().catch(searchError);
      };
      listCards().catch(searchError);
    }
  }
  function nav(key, { reviewHandled = false, preserveToast = false, archRev = '', runId = '' } = {}) {
    if (document.querySelector('[data-ingesting]')) return toast('正在解析文档，请稍候完成后再切换页面。');
    if ($('firstProject')?.dataset.busy) return toast('正在建立项目，请稍候完成后再切换页面。');
    const creating = $('firstProject') && hasOtherDraft();
    if (!confirmDraftExit(creating ? '项目名称和目标' : '', { reviewHandled }) || !closeDrawer(false, true)) return;
    if (!preserveToast) $('toast').hidden = true;
    setMenu(false);
    if (pmic && !project() && key === 'memory') key = 'archive';
    if (!project() && !['team', 'home', 'archive'].includes(key)) {
      if (key === 'review' && state.hasTrial) return openReview('TEST');
      return newProject();
    }
    rememberTask();
    close();
    leaveReview();
    if (pmic && key === 'archive') {
      key = 'memory';
      libraryFilter = 'archive';
    }
    if (pmic && key === 'runs') {
      key = 'flow';
      flowView = 'run';
      selectedRunId = runId || selectedRunId || state.runs[0]?.id || '';
    }
    if (key === 'arch') {
      selectedArchRev = archRev;
      archDraftCount = 0;
    }
    page = key;
    render();
    window.scrollTo(0, 0);
    if (pmic && page === 'flow') return $('flowReader')?.ready ?? true;
    if (page === 'team') return true;
  }
  function startFlow(d = defaultTask(), { carryingReview = false } = {}) {
    if (projectReadOnly()) { tell(readOnlyHint); return false; }
    if (!confirmDraftExit(hasFlowDraft() ? '任务草稿' : '', { carryingReview }) || !closeDrawer(false, true)) return false;
    close();
    leaveReview();
    const next = recommendedTaskBudget(d, d.budget || DEFAULT_CONTEXT_BUDGET);
    d.budget = leanPmicTier(d) ? next : Math.max(d.budget || DEFAULT_CONTEXT_BUDGET, next);
    taskDraft = d;
    planDraft = pmic ? { syncedIdea: '', syncedTweak: '', ...taskSources(d) } : {};
    if (pmic && d.activeTierPreset) planDraft.activeTierPreset = d.activeTierPreset;
    if (pmic && d.replacesRunId) planDraft.replacesRunId = d.replacesRunId;
    if (pmic && d.task && d.deliveryTarget && !d.taskTier)
      Object.assign(planDraft, { targetCustom: true, deliveryTarget: d.deliveryTarget });
    if (pmic) flowView = 'compose';
    page = 'flow';
    flowDirty = !!d.task;
    render();
    window.scrollTo(0, 0);
    return true;
  }
  function busy() {
    return state.runs.some((v) => v.steps.some((s) => ['running', 'queued'].includes(s.state)));
  }
  let watch = null, watchTimer, roomDirty = false, changedTick = null;
  let pollFailures = 0, watchFailures = 0, tickRetries = 0;
  function retryDelay(attempt, retryAfter) {
    const base = Math.min(30000, 1000 * 2 ** Math.min(attempt, 5));
    const delay = Math.min(30000, base + Math.random() * base * 0.25);
    if (!retryAfter) return delay;
    const wait = /^\d+$/.test(retryAfter) ? Number(retryAfter) * 1000 : Date.parse(retryAfter) - Date.now();
    return Number.isFinite(wait) && wait > 0 ? Math.min(2147483647, wait + Math.random() * 250) : delay;
  }
  function resetBackoff() {
    pollFailures = watchFailures = tickRetries = 0;
    clearTimeout(watchTimer);
    watchTimer = null;
  }
  function cancelWatch() {
    clearTimeout(watchTimer);
    watchTimer = null;
    const prev = watch;
    watch = null;
    prev?.controller.abort();
  }
  async function watchRoom() {
    const pid = project(), tick = state.collab?.tick;
    if (!pid || !tick || stopped || sessionExpired || offline || document.hidden || state.collab.paused ||
        roomDirty || tick === changedTick) return cancelWatch();
    if (watch && (watch.pid !== pid || watch.tick !== tick)) cancelWatch();
    if (watch || watchTimer || updating) return;
    const controller = new AbortController(), current = { pid, tick, controller };
    watch = current;
    let delay = 500;
    try {
      const signal = anySignal([controller.signal, AbortSignal.timeout(24000)]);
      const answer = await api({ read: 'collabWait', project: pid, tick }, undefined, false, signal);
      if (watch !== current) return;
      watchFailures = 0;
      if (answer?.changed) {
        watch = null;
        changedTick = tick;
        roomDirty = true;
        // An in-flight snapshot may predate the notification. Its finally block drains this flag.
        if (!updating) void refresh();
        return;
      }
    } catch (err) {
      if (watch !== current) return;
      delay = retryDelay(watchFailures++, err.retryAfter);
    }
    watch = null;
    watchTimer = setTimeout(() => {
      watchTimer = null;
      watchRoom();
    }, delay);
  }
  function arm(failureDelay) {
    clearTimeout(pollHandle);
    if (stopped || document.hidden || sessionExpired) return cancelWatch();
    if (roomDirty && !offline) return void refresh();
    if (changedTick !== state.collab?.tick || state.collab?.paused) {
      changedTick = null;
      tickRetries = 0;
    }
    watchRoom();
    const otherRunning = pmic && state.crossProjectRuns?.some((r) => ['running', 'queued', 'waiting'].includes(r.state));
    const delay = failureDelay ?? (changedTick ? retryDelay(tickRetries++) : busy() || otherRunning ? 1800 : 12000);
    pollHandle = setTimeout(() => refresh(), delay);
  }
  function isWriting() {
    const n = document.activeElement;
    return (
      pointerDownActive ||
      ingestingOrCreating() ||
      $('panel').open ||
      viewing ||
      drawer ||
      n?.matches('input,textarea,select,[contenteditable="true"]') ||
      !!$('captureForm')?.dataset.busy ||
      !!$('firstProject') ||
      !!$('flowForm')
    );
  }
  const frozenSurfaces = new Map();
  function freezeProjectSurfaces() {
    for (const id of ['shell', 'knowledgeDrawer', 'inspector', 'panel', 'pmicAssistRoot']) {
      const el = $(id);
      if (!el || frozenSurfaces.has(el)) continue;
      frozenSurfaces.set(el, { inert: el.inert, activeDrawer: el === drawer?.el });
      el.inert = true;
    }
  }
  function restoreProjectSurfaces() {
    for (const [el, { inert, activeDrawer }] of frozenSurfaces) {
      // A successful switch can close a drawer that was interactive before the reads.
      el.inert = inert || (activeDrawer && el !== drawer?.el);
    }
    frozenSurfaces.clear();
  }
  function beginProjectChange() {
    rememberTask();
    projectEpoch++;
    moduleArchCache.clear();
    cancelWatch();
    resetBackoff();
    changedTick = null;
    roomDirty = false;
    closeDrawer(false, true);
    changeObserver?.disconnect();
    clearProjectTimers();
    close();
    leaveReview();
  }
  let deferredSwitch = '';
  async function projectSnapshot(pid, after, key, force) {
    const was = project();
    let switching = pid !== was;
    const load = async (data) => {
      if (key !== seq) return;
      const next = data || state, id = next.project?.id || '';
      if (!Array.isArray(next.projects) || !Array.isArray(next.cards) || !Array.isArray(next.runs) ||
          (!data && switching) || (id && !next.projects.some((p) => p.id === id)))
        throw Error('项目状态不完整，请刷新后核对。');
      if (!switching && was !== id) {
        // A poll can encounter a parked cut-in form or see a project before its cards are saved.
        if ((pmic && assistant?.hasParkedDraft?.()) || (!was && hasInputDraft())) {
          pendingRender = true;
          return;
        }
        if (hasInputDraft() && ((!force && deferredSwitch === was) || !canSwitch())) {
          deferredSwitch = was;
          online(false, '原项目已不可用，未提交的输入仍保留在本页。请先复制需要的内容，再刷新项目列表。');
          return;
        }
        // A poll discovered that the open project disappeared. Stop its live review
        // before reading another project's materials, but keep the reader mounted.
        freezeProjectSurfaces();
        if (viewing) leaveReview();
        switching = true;
      }
      deferredSwitch = '';
      const rd = id ? await api({ read: 'reviews', project: id }) : { items: [], sandboxes: [], scratch: {} };
      return { data, next, id, rd, was };
    };
    try {
      const data = await readState(pid, after);
      if (key !== seq) return;
      if (pid && data?.project?.id === pid && Array.isArray(data.projects) && !data.projects.some((p) => p.id === pid))
        return load(await readState('', ''));
      return await load(data);
    } catch (error) {
      if (key !== seq || !pid || ![400, 404, 409].includes(error.status)) throw error;
      // A second tab may archive the project between the state and reviews requests.
      // Only drop the selection after a fresh unfiltered list confirms its removal.
      const latest = await readState('', '');
      if (key !== seq) return;
      if (!Array.isArray(latest?.projects) || latest.projects.some((p) => p.id === pid)) throw error;
      return load(latest);
    }
  }
  function drawingOptionsSignature(data) {
    return JSON.stringify([data.items, data.sandboxes || []].map((rows) =>
      rows.map((item) => [item.id, item.rev, item.sha, item.state, item.isCurrent, item.shared, item.localSourceDigest || ''])));
  }
  function teamDrawingsSignature(data) {
    return JSON.stringify(data.items.filter((d) => d.shared && d.isCurrent).map((d) =>
      [d.id, d.rev, d.sha, d.subject, d.major, d.domain, d.remoteDomain, d.ownerName, d.remoteAuthor]));
  }
  function sameFlowInputs(prev, prevReviews) {
    return prev.version === state.version && prev.project?.rev === state.project?.rev &&
      prev.enabled === state.enabled && prev.model === state.model &&
      JSON.stringify(prev.skills || []) === JSON.stringify(state.skills || []) &&
      drawingOptionsSignature(prevReviews) === drawingOptionsSignature(reviewData);
  }
  function refreshCardDeck() {
    if ($('specTiles')) {
      clearTimeout(specSearchTimer);
      $('specsTopBand').innerHTML = goalPanel() + specOverviewPanel();
      const goal = document.querySelector('#content .page-heading [data-do="goal"]');
      if (goal) goal.textContent = specGoalLabel();
      listSpecs().catch(searchError);
    } else if ($('tiles')) {
      clearTimeout(timerSearch);
      if ($('libraryFilters')) $('libraryFilters').outerHTML = libraryTabs();
      listCards().catch(searchError);
    }
  }
  let activeRefresh;
  function collabControls(room) {
    return JSON.stringify([room?.enabled, room?.isHost, room?.memberId, team.domains(room),
      room?.members?.map((m) => [m.memberId, m.domains]), room?.lastSeq, room?.paused, room?.online,
      room?.catchingUp, room?.sharedArchitecture?.at, room?.keyringError]);
  }
  async function refresh(pid = project(), force = false, preserveFocus = false) {
    if (stopped || sessionExpired) return;
    if (updating && (!force || $('shell').inert)) return;
    // Background imports can finish while the new view is still loading.
    activeRefresh = refreshProject(pid, force, preserveFocus);
    return activeRefresh;
  }
  async function refreshProject(pid, force, preserveFocus) {
    const key = ++seq, previous = project(), switching = pid !== previous;
    // Keep the old architecture/run and its reading position until both reads succeed.
    if (switching) freezeProjectSurfaces();
    let current = guardUI();
    let failureDelay;
    updating = key;
    clearTimeout(pollHandle);
    roomDirty = false;
    try {
      const snapshot = await projectSnapshot(pid || '', force || changedTick ? '' : state.cursor || '', key, force);
      if (!snapshot || seq !== key) return;
      const { data, next, id, rd, was } = snapshot;
      if (!Array.isArray(rd?.items)) throw Error('审阅清单不完整，请刷新后核对。');
      const changed = !!data || JSON.stringify(rd) !== JSON.stringify(reviewData);
      if (was !== id) {
        const keepArchive = inArchive() && was && !next.projects.some((p) => p.id === was);
        beginProjectChange();
        current = guardUI();
        clearDrafts();
        // Only preserve the archive view when the previous project has been removed.
        if (!keepArchive) page = 'home';
        else if (pmic) libraryFilter = 'archive';
      }
      if (was === id && state.collab?.enabled && next.collab?.enabled) {
        const prior = new Set(team.pending(state.collab).map((d) => d.id + d.state));
        const fresh = team.pending(next.collab).find((d) => !prior.has(d.id + d.state));
        const previousRequests = new Set(team.incomingTakeovers(state.collab).map((t) => t.id));
        const request = team.incomingTakeovers(next.collab).find((t) => !previousRequests.has(t.id));
        if (request) toast(request.fromName + ' 申请接手 ' + team.domainLabel(request.domain) + ' 模块');
        else if (fresh) toast((fresh.state === 'delivered' ? '新版待回验 · ' : fresh.state === 'clarify' ? '待补充 · ' : '新需求待接单 · ') + short(fresh.title));
        else if (rd.items.some((d) => d.origin === 'peer' && !reviewData.items.some((v) => v.id === d.id)))
          toast('已收到团队交接图纸，可在工程审阅中打开。');
      }
      const sourcesChanged = (viewing || drawer?.refresh) && data && JSON.stringify(state.runs) !== JSON.stringify(next.runs);
      const cardsChanged = pmic && was === id && state.version !== next.version;
      // Keep the reading position, text selection and local table scrolls during unrelated job updates.
      const viewedRev = Number($('archPage')?.architecture?.rev);
      const sameReport = pmic && page === 'arch' && !force && was === id && $('archPage')?.architecture &&
        !cardsChanged && state.project?.rev === next.project?.rev &&
        state.architectures?.[0]?.staleRefCount === next.architectures?.[0]?.staleRefCount &&
        state.architectures?.find((a) => a.rev === viewedRev)?.engineeringVerified ===
          next.architectures?.find((a) => a.rev === viewedRev)?.engineeringVerified &&
        state.architectures?.[0]?.rev === next.architectures?.[0]?.rev;
      const prev = state, prevReviews = reviewData, wasReadOnly = pmic && projectReadOnly();
      state = next;
      if (pmic && data && was === id && $('flowForm')) syncPersonalPolicies();
      if (pmic) for (const [part, batch] of batchAudits) pruneBatch(part, batch);
      acceptReviews(rd, sourcesChanged);
      if (pmic) syncAssistant(); // Polling can update the reader or defer render while typing.
      // A background poll in a different tab must not restore its old choice after an archive.
      if (was !== id || switching) remember(id);
      const warnings = [...new Set(Object.values(state.failures || {}))].join('　');
      online(true, warnings);
      if (renderFailed || renderedEpoch !== projectEpoch) {
        render();
        return current() && id === pid;
      }
      if (!changed && !force && !(pendingRender && !isWriting())) return;
      const background = (pmic || inArchive()) && !force && was === id && !viewing && !drawer && !$('panel').open &&
        (!pmic || (wasReadOnly === projectReadOnly() && collabControls(prev.collab) === collabControls(state.collab)));
      if (pmic && was === id && page === 'flow' && !viewing && !drawer) {
        if (flowView === 'run' && selectedRunId && !run(selectedRunId)) {
          render();
          return current() && id === pid;
        }
        const rail = document.querySelector('.flow-rail');
        if (rail) {
          const scroll = rail.scrollTop;
          updatePolledHtml(rail, flowRail());
          rail.scrollTop = scroll;
        }
        if (background && flowView === 'compose' && sameFlowInputs(prev, prevReviews)) {
          bar();
          return current() && id === pid;
        }
        if (flowView === 'run' && $('flowReader') && $('flowReader').dataset.runid === selectedRunId) {
          bar();
          pendingRender = false;
          if (!selectedRunId && state.runs.length) render();
          else if (selectedRunId) await openRun(selectedRunId, true);
          return current() && id === pid;
        }
      }
      const registryChanged = pmic && page === 'memory' && JSON.stringify(prev.pdkRegistry) !== JSON.stringify(state.pdkRegistry);
      if (background && !pendingRender && !registryChanged) {
        if (pmic && page === 'home' && $('runNow') && !$('choiceSpot').contains(document.activeElement) &&
            prev.projectProfile?.topCell === state.projectProfile?.topCell &&
            JSON.stringify(prev.projectCadence) === JSON.stringify(state.projectCadence)) {
          bar();
          renderInbox();
          renderWork();
          return current() && id === pid;
        }
        if (sameReport || (inArchive() && JSON.stringify(prev.archiveStats) === JSON.stringify(state.archiveStats)) ||
            (page === 'review' && !cardsChanged && prev.project?.rev === state.project?.rev &&
              !sourcesChanged && drawingOptionsSignature(prevReviews) === drawingOptionsSignature(rd) &&
              JSON.stringify(prevReviews.scratch) === JSON.stringify(rd.scratch)) ||
            (page === 'team' && !cardsChanged && JSON.stringify(prev.collab) === JSON.stringify(state.collab) &&
              teamDrawingsSignature(prevReviews) === teamDrawingsSignature(rd))) {
          if (sameReport) refreshArchProgress($('archPage'));
          bar();
          return current() && id === pid;
        }
        if ((page === 'specs' || (page === 'memory' && !inArchive())) &&
            JSON.stringify(prev.collab?.cardProposals) === JSON.stringify(state.collab?.cardProposals)) {
          const update = cardsChanged || prev.project?.rev !== state.project?.rev;
          if (!update || $(page === 'specs' ? 'specTiles' : 'tiles')) {
            if (update) refreshCardDeck();
            bar();
            return current() && id === pid;
          }
        }
      }
      if (drawer) {
        pendingRender = true;
        bar();
        try { drawer.refresh?.(sourcesChanged); }
        catch (e) { tell(e.message); }
        const form = $('panelForm');
        if ($('panel').open && form?.dataset.runid) await openRun(form.dataset.runid, true);
        return current() && id === pid;
      }
      const flowBusy = was === id && (!pmic || flowView === 'compose') && Boolean($('draftPlanBtn')?.disabled || $('preview')?.disabled ||
        ($('flowForm') && planDraft.doc?.saving));
      if (!flowBusy && ((force && !preserveFocus && !$('firstProject')) || was !== id || !isWriting())) {
        if (was === id) rememberTask();
        if (!viewing) render();
        else bar();
      } else {
        pendingRender = true;
        bar();
        // Keep mounted lists current while an editor or focused input defers the full render.
        if (cardsChanged) refreshCardDeck();
        const f = $('panelForm');
        if (f?.dataset.runid && $('panel').open) await openRun(f.dataset.runid, true);
        else if (page === 'home' && $('runNow')) {
          if (!$('choiceSpot').contains(document.activeElement)) renderInbox();
          renderWork();
        }
      }
      return current() && id === pid;
    } catch (e) {
      if (key !== seq) return;
      failureDelay = retryDelay(pollFailures++, e.retryAfter);
      // Only a failure during the commit itself can have invalidated the old shell.
      if (previous && project() === previous && renderedEpoch !== projectEpoch && !renderFailed) render();
      online(
        false,
        e.name === 'TimeoutError' || e instanceof TypeError
          ? '暂时无法连接本机服务。输入仍在，恢复连接后请先核对记录。'
          : e.message,
      );
    } finally {
      if (key === seq) {
        restoreProjectSurfaces();
        updating = 0;
        if (!failureDelay) pollFailures = 0;
        arm(failureDelay);
      }
    }
  }
  async function action(k, key, b) {
    // A link in the reading pane can replace the entire dialog. Resolve any draft first.
    if (companion && b.closest('.dialog-main') &&
        !['close', 'toggleClamp', 'worker', 'jobPage', 'operate', 'collect', 'retire', 'proposeCardRetire'].includes(k) &&
        !closeSubPanel()) return;
    if ($('firstProject')?.dataset.busy && ['project', 'modelRouting', 'routing'].includes(k))
      return toast('正在建立项目，请稍候再操作。');
    if (projectWriteActions.has(k) && projectReadOnly()) return tell(readOnlyHint);
    if (k === 'teamAdoptSketch' || k === 'teamSketch') openIntent++;
    if ((pmic && k === 'teamProposalFocus') || (k.startsWith('teamProposal') && !team.pendingKnowledge)) return proposalAction(k, key, b);
    if (k.startsWith('team')) return team.action(k, key, b);
    switch (k) {
      case 'toggleClamp':
        return toggleClamp(b);
      case 'inboxMore':
        inboxExpanded = !inboxExpanded;
        return renderInbox();
      case 'focusRun':
        return focusRun(key);
      case 'knowledge': {
        const kp = b.dataset.kp;
        const potential = kp === 'potential' ? knowledgeStats().potential[0] : null;
        return openKnowledge({
          view: key === 'evolution' ? 'evolution' : 'layers',
          lens: ['stale', 'draft'].includes(kp) ? kp : 'current',
          runId: potential?.id,
        });
      }
      case 'source': {
        const c = card(key);
        const from = state.runs.find((r) => r.steps.some((s) => s.id === c?.sourceJob));
        return openKnowledge({ view: 'evolution', lens: c?.stale ? 'stale' : c?.state === 'draft' ? 'draft' : 'current',
          focus: key, runId: from?.id });
      }
      case 'inspect':
        return openInspector(key, b.hasAttribute('data-index') ? { index: Number(b.dataset.index) } : null);
      case 'closeDrawer':
        return closeDrawer();
      case 'answerChoice':
        return answerChoice(key, b);
      case 'routing':
      case 'modelRouting':
        return modelRouting();
      case 'openTeamJoin':
        nav('team');
        if (page === 'team') return team.action('teamJoin');
        return;
      case 'collabClearCorruptKeys': {
        if (!state.collab?.keyringError || !confirm('确认清理损坏的协同密钥库？本机所有团队连接将断开，成员副本会转为只读。主机需释放旧席位，之后需要重新配对。')) return;
        const current = guardUI();
        const result = await post({ action: 'collabClearCorruptKeys', confirmed: true, requestId: uid() });
        if (!current()) return;
        if (await refresh(project(), true, true) && !state.collab?.keyringError) b.closest('[role="alert"]')?.remove();
        if (current()) toast(result.cleared ? '协同密钥库已清理，请重新配对。' : '协同密钥库无需清理。');
        return;
      }
      case 'openProjectProfile':
        if (pmic) return openProjectProfile();
        return;
      case 'openGlobalPdkRegistry':
        if (!pmic || !discardPanel()) return;
        close();
        pdkRegistryOpen = true;
        nav('memory');
        requestAnimationFrame(() => $('pdkRegistryPanel')?.scrollIntoView({ block: 'start' }));
        return;
      case 'profileGoal':
        if (pmic && discardPanel()) return goalEdit();
        return;
      case 'profileRegister':
        if (pmic) return b.form?.registerProfile?.(key);
        return;
      case 'previewProjectProfile':
        if (pmic) return b.form?.previewProfile?.();
        return;
      case 'acceptObservedScan':
        if (pmic) return acceptObservedScan();
        return;
      case 'checkCadenceUpdates':
        if (pmic) return checkCadenceUpdates(true);
        return;
      case 'openCutIn':
        if (pmic && !ingestingOrCreating() && (!$('panel').open || discardPanel()))
          return assistant.openCutInModal({ existingProject: key !== 'new' && !!project() });
        return;
      case 'openExternalLibrary':
        if (pmic) return openExternalLibraryModal({ preferTarget: key });
        return;
      case 'scanExternalFolderPath':
        if (pmic) return b.form?.inspectFolder?.();
        return;
      case 'runAiExternalSynthesize':
        if (pmic) return b.form?.runAiExternalSynthesize?.();
        return;
      case 'extractModuleArchFromRun': {
        if (!pmic) break;
        const { blockId, blockName } = b.dataset, r = runForAction(key);
        const sysArchRev = $('archPage')?.architecture?.rev || r?.coreArchRev || r?.sourceArchRev;
        const epoch = projectEpoch;
        const res = await mutation({ action: 'saveModuleArchitecture', runId: key,
          ...(blockId ? { moduleId: blockId } : {}), ...(blockName ? { moduleName: blockName } : {}),
          ...(sysArchRev ? { sysArchRev } : {}) }, (b.dataset.rid ||= uid()));
        if (epoch === projectEpoch && !stopped) return refreshModuleArchitecture(res, blockId, blockName);
        return;
      }
      case 'openModuleSignalFlow':
        if (pmic) return openSignalFlowModal({ scope: 'module', moduleId: key, moduleName: b.dataset.blockName || '',
          sysArchRev: $('archPage')?.architecture?.rev || state.architectures?.[0]?.rev || 0 });
        return;
      case 'openPatchSystemArch':
        if (pmic) return openPatchSystemArch(key, b.dataset.rev);
        return;
      case 'exportModuleArchMd':
      case 'exportModuleArchSvg':
      case 'exportModuleArchVa': {
        if (!pmic) break;
        const { moduleArchitecture: detail } = await loadModuleArchitecture(key, b.dataset.rev);
        const safeName = short((detail.moduleName || key).replace(/[<>:"/\\|?*\x00-\x1f]/g, '_')
          .replace(/^[.\s]+|[.\s]+$/g, '') || '模块', 80, 80, '');
        return { exportModuleArchMd, exportModuleArchSvg, exportModuleArchVa }[k](detail, safeName);
      }
      case 'openSignalFlowModal':
      case 'drawingToSignalFlow':
        if (pmic) return openSignalFlowModal({ basis: key });
        return;
      case 'openCadenceEnv':
        if (pmic && ($('panelForm')?.cutIn || discardPanel())) return assistant.openCadenceEnvModal();
        return;
      case 'openSkillLibrary':
        if (pmic && (!$('panel').open || discardPanel())) return openSkillLibrary();
        return;
      case 'newSkill':
        if (pmic) return skillEditor();
        return;
      case 'editSkill':
      case 'scanSkills':
      case 'importLocalSkill':
      case 'toggleSkill':
      case 'deleteSkill':
        return skillAction(k, key, b.form, b.dataset);
      case 'saveProviderKey':
      case 'clearProviderKey':
        return changeProviderKey(k === 'clearProviderKey');
      case 'pmicPreset':
        if (pmic) applyPmicPreset(b.form, key);
        return;
      case 'undoPmicPreset':
        if (pmic) undoPmicPreset(b.form);
        return;
      case 'inheritRoute': {
        const row = b.closest('.route-row');
        for (const select of row.querySelectorAll('select')) select.value = '';
        syncRoute(row, 'provider');
        if (pmic) {
          clearPmicPresetUndo(b.form);
          syncPmicGroups(b.form);
        }
        $('panelForm').dataset.routeDirty = $('panelForm').dataset.unsaved = '1';
        return;
      }
      case 'nav':
        if (pmic && b.closest('.pmic-lifecycle-strip')) {
          if (key === 'memory') resetMemoryFilters();
          if (key === 'specs') resetSpecFilters(b.dataset.status || 'all');
          if (key === 'runs') return nav('runs', { runId: state.runs[0]?.id });
        }
        return nav(key);
      case 'menu':
        setMenu(true);
        return;
      case 'closeMenu':
        setMenu(false);
        return;
      case 'guide':
        window.open('/manual', '_blank', 'noopener,noreferrer');
        return;
      case 'refresh':
        resetBackoff();
        rememberTask();
        return refresh(project(), true);
      case 'project':
        if (canSwitch()) {
          closeDrawer(false, true);
          return newProject();
        }
        return;
      case 'export':
        if (confirm('交接包包含项目知识、修订记录、工作索引及只读回执中的相对路径。请妥善保存本机文件。继续下载？'))
          await file('export', { version: state.version });
        return;
      case 'shutdown': {
        if (!state.coreOnly || offline) return tell(pmic ? '请从桌面「PMIC辅助工作台」图标或右下角系统托盘管理后台服务。' : '请从核心工作台入口停止服务。');
        if (busy()) return tell('还有工作正在运行。请先查看' + (pmic ? '「AI 作业」' : '工作记录') + '，完成或停止相关任务后再退出。');
        const service = pmic ? '本机 PMIC辅助工作台服务' : '本机核心工作台';
        const lost = drawerHasDraft() || viewing?.hasSourceDraft?.() ? '未保存的本机文件位置标注和其他输入' : '未提交的输入';
        if (!confirm(`停止${service}？${lost}将丢失。`)) return;
        const response = await fetch('/api/action', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-AW-Token': token },
          body: JSON.stringify({ action: 'shutdown' }),
          signal: AbortSignal.timeout(9000),
        });
        if (!response.ok) throw Error('未能确认服务已退出。');
        stopped = true;
        assistant?.lock();
        seq++;
        projectEpoch++;
        moduleArchCache.clear();
        closeDrawer(false, true);
        changeObserver?.disconnect();
        comparisons.clear();
        close();
        leaveReview();
        cancelWatch();
        clearTimeout(pollHandle);
        clearProjectTimers();
        token = '';
        online(false, pmic ? '服务正在退出。需要时可双击桌面「PMIC辅助工作台」图标或从右下角系统托盘重新启动。' :
          '服务正在退出。需要继续时，请双击「打开核心工作台」。');
        return;
      }
      case 'close':
        if (!discardPanel()) return;
        return close();
      case 'closeSubPanel':
        return closeSubPanel();
      case 'setSubDock':
        return setSubDock(key);
      case 'quoteSelection':
        return quoteSelection(key);
      case 'newCard':
        return cardEditor();
      case 'newSpecCard':
        if (pmic) return specEditor();
        break;
      case 'importDocCards':
        return importDocCards();
      case 'importPlanDocCards':
        return importPlanDocCards(b.form);
      case 'archiveProject':
        return archiveProject();
      case 'archiveCategory':
        archiveFilters.category = key;
        for (const item of $('archiveCatFilters').children) {
          item.classList.toggle('sel', item === b);
          item.setAttribute('aria-pressed', String(item === b));
        }
        return loadArchives();
      case 'selectArchive':
        return selectArchive(key);
      case 'exportArchiveZip':
        return file('archiveExport', { id: key });
      case 'restoreArchiveCard':
        return restoreArchiveCard(key, b);
      case 'newPersonalCard':
        return cardEditor({ library: 'personal' });
      case 'promoteCard':
        return showCard(key, 'promote');
      case 'absorbCard':
        return showCard(key, 'absorb');
      case 'proposeCardEdit':
        return showCard(key, 'propose');
      case 'proposeCardRetire':
        return retire(key, Number(b.dataset.rev), true);
      case 'card':
        return openCard(key, b.dataset.rev);
      case 'edit':
        return showCard(key, true);
      case 'retire':
        return retire(key, Number(b.dataset.rev));
      case 'organize':
        return cardEditor({ body: $('captureText').value }, quickAdvice(advice), true);
      case 'dismissDocWarning':
        return b.closest('.doc-bg-status').remove();
      case 'repairDocGoal':
      case 'openDocSpecs': {
        const unavailable = () => {
          b.closest('.doc-bg-status')?.remove();
          toast('原项目已归档或不存在。', true);
        };
        if (!state.projects.some((item) => item.id === key)) return unavailable();
        if (ingestingOrCreating() || $('captureForm')?.dataset.busy || $('preview')?.disabled)
          return toast('请等当前操作结束后再处理导入提醒。');
        if (key !== project() && !canSwitch()) return;
        const landed = await refresh(key, true, true);
        if (project() !== key) return unavailable();
        if (landed) return k === 'repairDocGoal' ? goalEdit() : nav('specs');
        return;
      }
      case 'goal':
        return goalEdit();
      case 'simplifyGoal':
        return goalEdit({ autoSimplify: true });
      case 'runSimplifyGoal':
        return b.form?.runSimplifyGoal?.();
      case 'distill':
        if (pmic && key && !canDistillNote(card(key))) return tell('只能整理本项目未过期的待核人工意见。');
        return startFlow({
          ...defaultTask('distill'),
          task: '整理勾选的意见，分别标明原话、设计理由、适用条件、反例和未决项。',
          notes: key ? [key] : [],
        });
      case 'useCard': {
        const c = pmic && card(key);
        if (pmic && b.dataset.rev && (c?.state !== 'active' || c.stale || b.dataset.rev !== String(c.rev)))
          return tell('本人知识已变化，请重新打开最新版并核对后再用于新任务。');
        return startFlow({ ...defaultTask(), include: [key],
          ...(c?.state === 'active' && !c.stale && cardLibrary(c) === 'personal' ?
            { personalIncludeRevs: new Map([[c.id, String(c.rev)]]) } : {}) });
      }
      case 'newFlow':
        return startFlow();
      case 'filterCockpitTier':
        if (!pmic || page !== 'home') break;
        cockpitTierFilter = cockpitTierFilter === key ? '' : key;
        renderCockpit();
        break;
      case 'toggleCockpitSignalFlow':
        if (!pmic || page !== 'home') break;
        cockpitSignalFlowOpen = !cockpitSignalFlowOpen;
        renderCockpit();
        $('moduleCoverageMap').querySelector('[data-do=toggleCockpitSignalFlow]')?.focus({ preventScroll: true });
        return;
      case 'retryCockpitArch':
        if (!pmic) break;
        cockpitArchCache = null;
        cockpitArchitecture(true);
        return renderCockpit();
      case 'cockpitModule':
      case 'relayDesignModule':
        if (pmic) return openCockpitModule(key);
        break;
      case 'relayNextStep':
        if (pmic) return relayNextStep(key);
        break;
      case 'relayArchRisk': {
        if (!pmic) break;
        const a = cockpitArchitecture();
        if (!a?.openRisks?.length || String(a.rev) !== key) return tell('架构已更新，请重新选择。');
        const risks = a.openRisks.slice(0, 2).join('\n');
        return startFlow({ ...defaultTask('design'), deliveryTarget: 'analysis', ...pmicContextualSubtasks('subblock_opt', risks),
          sourceArchRev: Number(a.rev),
          task: `依据项目架构 V${a.rev}，专项核算并消解待验证风险：\n${risks}` });
      }
      case 'relayFirstSandbox':
        if (!pmic) break;
        nav('review');
        if (page === 'review') return sandboxEditor();
        break;
      case 'flowCompose':
        if (pmic && flowView !== 'compose') {
          flowView = 'compose';
          return nav('flow');
        }
        if (pmic) $('roughIdea')?.focus();
        break;
      case 'selectFlowRun':
        if (pmic) return openRun(key);
        break;
      case 'drillSubblockOpt':
        if (pmic) return drillSubblockOpt(b.dataset.run, b.dataset.step, b.dataset.blocker);
        break;
      case 'adoptVerdictSandbox':
      case 'adoptWinnerToSystemArch':
      case 'continueWinnerRun':
      case 'captureVerdictCounterexamples':
        if (pmic) return verdictAction(k, key);
        break;
      case 'distillJobCards':
        if (pmic) return distillCards({ jobId: key, stepVersion: Number(b.dataset.rev) });
        break;
      case 'newArchEvalFlow':
        if (!pmic) break;
        return startFlow({ ...defaultTask('design'), deliveryTarget: 'analysis',
          ...pmicContextualSubtasks('subblock_opt', '', 'arch_eval'), activeTierPreset: 'arch_route_eval', tags: ['架构选型'],
          task: '围绕本项目目标规格与目标 PDK 器件能力，对 3 条候选系统架构路线开展同工况横向定量比选（控制环路与瞬态上限、静态电流 Iq 总账、功率损耗与面积大账、外围 BOM 与量产风险），给出推荐主架构路线。',
          accept: tierPresetAcceptance.arch_route_eval });
      case 'reevaluateAllArchs':
        if (!pmic) break;
        return reevaluateAllArchitectures(key);
      case 'reconcileArchFromModules': {
        if (!pmic) break;
        const root = $('archPage');
        const a = page === 'home' ? cockpitArchitecture() : root?.architecture;
        if (root?.getAttribute('aria-busy') === 'true' || (a && String(a.rev) !== key)) return tell('架构已更新，请重新选择。');
        return reconcileArchFromModules(a);
      }
      case 'newArchFlow':
        if (!pmic) break;
        return startFlow({ ...defaultTask('design'), deliveryTarget: 'architecture', ...pmicContextualSubtasks('system'),
          activeTierPreset: 'system_4mod', accept: tierPresetAcceptance.system_4mod });
      case 'downloadArchVeriloga': {
        if (!pmic) break;
        const root = $('archPage'), a = root?.architecture;
        if (!a || String(a.rev) !== key || root.getAttribute('aria-busy') === 'true')
          return tell('架构已变化，请重新选择版本。');
        const blocks = root.report.verilogA;
        if (!blocks.length) return tell('当前版本未找到完整的 Verilog-A 代码块。');
        return downloadBlob(new Blob([blocks.join('\n\n') + '\n'], { type: 'text/plain;charset=utf-8' }), `pmic_arch_v${a.rev}.va`);
      }
      case 'publishRunArch':
        if (!pmic) break;
        if (!canPublishRunArch(runForAction(key))) return tell('仅可收录已交付的系统级或项目架构作业。');
        return saveArch({ action: 'publishRunArchitecture', runId: key }, b);
      case 'releasePausedRun':
        if (!pmic) break;
        return releasePausedRun(run(key), b);
      case 'archDrafts':
        if (!pmic) break;
        resetMemoryFilters('draft');
        return nav('memory');
      case 'latestArch':
        if (!pmic || !$('archPage')) break;
        selectedArchRev = '';
        archDraftCount = 0;
        return initArch();
      case 'collabPublishArch': {
        const root = $('archPage'), a = root?.architecture;
        if (!pmic || !state.collab?.enabled || !canEditGoal() || !a || String(a.rev) !== key ||
            root.getAttribute('aria-busy') === 'true') return tell('请核对当前团队席位与架构版次。');
        const current = guardUI(), pid = project();
        await mutation({ action: 'collabPublishArch', rev: a.rev }, (b.dataset.rid ||= uid()));
        if (current() && await refresh(pid, true)) toast('已提交架构与信号流图 V' + a.rev + ' 供团队同步。');
        return;
      }
      case 'adoptSharedArch': {
        const shared = state.collab?.sharedArchitecture;
        if (!pmic || !shared || String(shared.at || '') !== key) return tell('团队架构已更新，请重新核对。');
        return saveArch({ action: 'adoptSharedArchitecture', sharedAt: shared.at }, b);
      }
      case 'zoomArch':
        if (!pmic) break;
        return zoomArch(b, key);
      case 'setArchEdgeMode': {
        if (!pmic) break;
        const host = b.closest('.arch-schematic, .archive-architecture, .cockpit-signal-flow, #archPage');
        const diagram = host?.querySelector('.arch-diagram-wrap');
        if (!diagram) break;
        diagram.dataset.edgeMode = key === 'all' ? 'all' : 'trunk';
        for (const button of host.querySelectorAll('[data-do=setArchEdgeMode]'))
          button.setAttribute('aria-pressed', String(button.dataset.key === diagram.dataset.edgeMode));
        return;
      }
      case 'clearArchBlock':
      case 'selectArchBlock':
      case 'designArchModule':
      case 'designArchSection':
      case 'refreshArchFromSpecs':
      case 'editArch':
      case 'distillArchBlock':
      case 'distillArchSection':
      case 'distillArchCards': {
        if (pmic && k === 'selectArchBlock' && b.closest('.cockpit-signal-flow')) return openCockpitModule(key, true);
        const root = $('archPage'), a = root?.architecture;
        if (!pmic || !a || root.getAttribute('aria-busy') === 'true') break;
        if (k === 'clearArchBlock' || (k === 'selectArchBlock' && b.classList.contains('is-active')))
          return selectArchBlock(null);
        const block = cleanArchTopology(a.topology).blocks.find((item) => item.id === key);
        if (k === 'selectArchBlock') return selectArchBlock(block);
        if (['designArchModule', 'designArchSection', 'refreshArchFromSpecs'].includes(k))
          return startArchTask(k, a, block, root.report.sections[Number(key)]);
        if (k === 'editArch') return editArch(a, root.report.markdown);
        if (k === 'distillArchBlock') {
          if (!block) return tell('请重新选择要提炼的模块。');
          return distillArchCards(a, block);
        }
        if (k === 'distillArchSection') return distillArchCards(a, root.report.sections[Number(key)]);
        return distillArchCards(a, String(window.getSelection?.() || '').trim());
      }
      case 'draftPlan':
        return draftPlan(b.form);
      case 'directDispatch':
        if (pmic) return b.form.submitDirectFlow();
        break;
      case 'applyTierPreset':
      case 'undoTierPreset':
      case 'addSubtask':
      case 'removeSubtask':
      case 'clearSubtasks':
        return editRdAssignment(b.form, k, key);
      case 'jumpFlowDetail':
        $('flowDetailPanel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        $('flowForm')?.elements.task?.focus({ preventScroll: true });
        return;
      case 'quickPreviewFlow':
        return $('flowForm')?.requestSubmit();
      case 'raiseBudgetPreview': {
        const f = $('flowForm');
        if (!f) return;
        f.elements.budget.value = key;
        planDraft.budgetCustom = true;
        flowDirty = true;
        rememberTask();
        close();
        // A pending refresh can replace the form while closing the dialog.
        $('flowForm')?.requestSubmit();
        planDraft.budgetCustom = false;
        return;
      }
      case 'staleSpecs':
      case 'pendingSpecs':
        if (!pmic) break;
        resetSpecFilters(k === 'staleSpecs' ? 'stale' : 'draft');
        return nav('specs');
      case 'specKindFilter':
        if (!pmic) break;
        specKind = key;
        specLimit = 32;
        return listSpecs();
      case 'batchAnalyzeCards':
        if (!pmic) break;
        return batchAnalyzeCards(key);
      case 'batchSelectAll':
        if (!pmic) break;
        return updateBatchSelection(key);
      case 'batchAdoptSelected':
        if (!pmic) break;
        return batchAdoptSelected(key);
      case 'clearBatchAudit':
        if (!pmic || key !== activeBatchPart()) break;
        if (batchAudits.get(key)?.adopting || batchAudits.get(key)?.busy) return;
        batchAudits.delete(key);
        return refreshBatchDeck(key);
      case 'openBatchMerge':
        if (!pmic) break;
        return openBatchMerge(key);
      case 'specFilter':
        if (!pmic) break;
        specFilter = key;
        specLimit = 32;
        return listSpecs();
      case 'toggleSpecCard':
        if (!pmic) break;
        return toggleDeckCard(key, b, specExpandExceptions);
      case 'toggleAllSpecs':
        if (!pmic) break;
        expandAllSpecs = !expandAllSpecs;
        specExpandExceptions.clear();
        return toggleAllDeckCards($('specTiles'), b, expandAllSpecs);
      case 'memKindFilter':
        if (!pmic) break;
        kind = key;
        limit = 32;
        return listCards();
      case 'toggleMemCard':
        if (!pmic) break;
        return toggleDeckCard(key, b, memDeck().exceptions);
      case 'toggleAllMem': {
        if (!pmic) break;
        const deck = memDeck();
        deck.all = !deck.all;
        deck.exceptions.clear();
        return toggleAllDeckCards($('tiles'), b, deck.all);
      }
      case 'toggleArchiveCard':
        if (!pmic) break;
        return toggleDeckCard(key, b, archiveExpandExceptions);
      case 'toggleAllArchiveCards':
        if (!pmic) break;
        expandAllArchive = !expandAllArchive;
        archiveExpandExceptions.clear();
        return toggleAllDeckCards($('archiveDetail'), b, expandAllArchive);
      case 'specMore':
        if (!pmic) break;
        specLimit += 32;
        return listSpecs();
      case 'pendingCards':
        resetMemoryFilters('draft');
        if (pmic && key === 'personal') libraryFilter = key;
        return nav('memory');
      case 'openPdkRegistry':
        if (pmic) {
          pdkRegistryOpen = !pdkRegistryOpen;
          render();
          $('openPdkRegistryBtn')?.focus({ preventScroll: true });
        }
        return;
      case 'pdkRegistryAction':
        if (pmic) return handleRegistryAction(b);
        return;
      case 'memPdkFilter':
        if (pmic) {
          memPdkFilter = key;
          limit = 32;
          return listCards();
        }
        return;
      case 'memRoleFilter':
      case 'memModuleFilter':
        if (pmic && libraryFilter === 'project') {
          if (k === 'memRoleFilter') memRoleFilter = key;
          else memModuleFilter = key;
          limit = 32;
          return listCards();
        }
        return;
      case 'openCompactChecklists':
        if (pmic) return openCompactChecklists();
        return;
      case 'libFilter':
        if (pmic) {
          pdkRegistryOpen = false;
          if (!project() && key !== 'archive') return newProject();
          resetMemoryFilters();
          libraryFilter = key;
          return render();
        }
        libraryFilter = key;
        limit = 32;
        return listCards();
      case 'filter':
        filter = key;
        limit = 32;
        return listCards();
      case 'more':
        limit += 32;
        return listCards();
      case 'resume':
        return resume(key);
      case 'advanceMaturityRun':
        if (pmic) return advanceMaturityRun(key);
        return;
      case 'releaseRunDecision':
        if (pmic) return releaseRunDecision(key);
        return;
      case 'returnRunFixes':
        if (pmic) return returnRunFixes(key);
        return;
      case 'dismissRun':
        if (pmic) return dismissRun(key);
        return;
      case 'refreshRetryStep':
        if (pmic) return refreshRetryStep(key, b.dataset.rev, b.dataset.run);
        return;
      case 'worker':
        return focusWorker(key);
      case 'run':
        return openRun(key);
      case 'toggleStepRaw': {
        const pane = $('flowReader'), step = b.closest('.task-block');
        if (!pmic || !pane?.contains(step) || step.dataset.step !== key) return;
        const formatted = step.querySelector(':scope > .pmic-step-markdown');
        const original = step.querySelector(':scope > pre.word');
        if (!formatted || !original) return;
        const raw = !stepRawSteps.has(key);
        if (raw) stepRawSteps.add(key);
        else stepRawSteps.delete(key);
        formatted.hidden = raw;
        original.hidden = !raw;
        delete formatted.dataset.resultStep;
        delete original.dataset.resultStep;
        delete original.dataset.rawStep;
        if (!raw) original.dataset.rawStep = key;
        (raw ? original : formatted).dataset.resultStep = key;
        b.textContent = raw ? '切换排版视图' : '查看原文';
        return;
      }
      case 'operate':
        if (pmic && b.dataset.pausedRun) return releasePausedRun(run(b.dataset.pausedRun), b);
        return operate(key, b.innerText, b.dataset.rev);
      case 'previous':
        return previous();
      case 'collect':
        return collect(key);
      case 'jobPage': {
        if (!b.dataset.rev || !b.dataset.sha) throw Error('缺少这次交付的版本凭据，请刷新后重试。');
        if (Object.hasOwn(b.dataset, 'localSourceDigest')) return downloadReviewPage(key, b.dataset, guardUI());
        return file('page', { id: key, sha: b.dataset.sha, rev: b.dataset.rev });
      }
      case 'jobReview':
      case 'jobSandbox':
        return jobReview(key, b.dataset, k === 'jobSandbox');
      case 'trial':
        return openReview('TEST');
      case 'trialDownload':
        return file('page', { id: 'TEST' });
      case 'reviewOpen':
        return openReview(key);
      case 'cleanupOrphans':
        return cleanupOrphans();
      case 'newReview':
        return proposalEditor();
      case 'newSandbox':
        return sandboxEditor();
      case 'forkSandbox':
        return forkToSandbox(reviewData.items.find((d) => d.id === key));
      case 'switchSandboxToProposal':
        if (!pmic || b.form?.dataset.busy || !discardPanel()) return;
        close();
        return sandboxToProposal(key);
      case 'sandboxToProposal':
        if (pmic) return sandboxToProposal(key);
        break;
      case 'promoteSandboxBaseline':
        if (pmic) return promoteSandboxToBaseline(key);
        break;
      case 'editSandbox': {
        const current = guardUI(true);
        const s = await get('review', { id: key });
        if (!current() || page !== 'review') return;
        if (s.state !== 'sandbox' || s.id !== key) throw Error('沙盒稿已变化，请重新核对。');
        return sandboxEditor(s);
      }
      case 'delSandbox': {
        const s = (reviewData.sandboxes || []).find((draft) => draft.id === key);
        if (!s || !confirm('删除本机沙盒稿「' + s.title + '」？已发出的随单示意副本不受影响。')) return;
        const current = guardUI();
        await checkSandboxVersion(s);
        if (!current()) return;
        await mutation({ action: 'deleteSandbox', id: key, rev: s.rev, sha: s.sha });
        if (!current() || !(await refresh(project(), true))) return;
        return toast('已删除本机沙盒稿。');
      }
      case 'addRow': {
        const group = $('rows-' + key);
        if (group.childElementCount >= 128) return tell('每组最多 128 行。');
        group.insertAdjacentHTML('beforeend', reviewRow(key));
        group.lastElementChild.querySelector('input').focus();
        return markRowsChanged();
      }
      case 'delRow':
        b.closest('.form-row')?.remove();
        return markRowsChanged();
    }
  }
  // Leave the document selectable and scrollable, but keep edits and commands in the sheet.
  function guardSheet(event) {
    const dialog = $('panel');
    if (!dialog.open || companion || !dialog.dataset.subdock || dialog.contains(event.target)) return;
    if (event.target.closest('#archPage .arch-toc a')) return;
    if (event.type === 'focusin' && event.target.closest?.('#content .audit-wrap, #content summary')) return;
    if (event.type === 'click' && (event.target.closest('[data-do=toggleClamp]') ||
        (event.target.closest('summary') && !event.target.closest('[data-do]')))) return;
    // A drag on a paragraph focuses its tabindex="-1" ancestor before selectstart.
    if (event.type === 'focusin' && event.target.tabIndex < 0 && !event.target.isContentEditable) return;
    if (event.type === 'pointerdown' && !event.target.closest('input,textarea,select,[contenteditable]')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.type === 'focusin') dialog.querySelector('.dock-pill.sel').focus({ preventScroll: true });
  }
  for (const name of ['pointerdown', 'focusin', 'click', 'submit']) document.addEventListener(name, guardSheet, true);
  document.addEventListener('input', (event) => {
    const box = event.target.closest('[data-choice]');
    if (boundToProject(box)) choiceDraft(box);
  });
  document.addEventListener('keydown', (event) => {
    if (event.defaultPrevented || event.isComposing) return;
    if (pmic && !locked && !stopped && event.altKey && !event.ctrlKey && !event.metaKey &&
        event.key.toLowerCase() === 'a' && !drawer && !$('panel')?.open && !$('pmicAssistRoot')?.inert &&
        !(window.matchMedia('(max-width: 970px)').matches && document.body.classList.contains('sideOpen'))) {
      event.preventDefault();
      if (!event.repeat) assistant.toggle();
      return;
    }
    // Repeated native close requests can fire a non-cancelable dialog "cancel" event.
    if (event.key === 'Escape' && $('panel').open && $('panel').dataset.subdock) {
      event.preventDefault();
      if (companion) return closeSubPanel();
      if (discardPanel()) close();
      return;
    }
    if (event.key === 'Escape' && !$('panel').open && drawer) {
      event.preventDefault();
      return closeDrawer();
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k' &&
        !drawer && !viewing && !$('panel').open && $('captureText')) {
      event.preventDefault();
      $('captureText').focus();
      return;
    }
    if (event.key === 'Escape' && !$('panel').open && document.body.classList.contains('sideOpen')) {
      event.preventDefault();
      setMenu(false);
      return;
    }
    if (pmic && (event.key === 'Enter' || event.key === ' ') && event.target.matches('[data-do=selectArchBlock]')) {
      event.preventDefault();
      event.target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
      return;
    }
    if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('[data-do=worker], .doc-upload-btn')) {
      event.preventDefault();
      event.target.click();
    }
  });
  window.matchMedia('(max-width: 970px)').addEventListener('change', () => setMenu(false));
  if (pmic) $('content').addEventListener('input', ({ target }) => {
    const key = activeBatchPart(), batch = batchAudits.get(key);
    if (!batch || batch.busy || batch.adopting) return;
    if (target.dataset.batchReason === key) batch.reason = target.value;
    else if (target.dataset.batchApplySuggested === key) batch.applySuggested = target.checked;
    else if (target.dataset.batchShareAdopted === key) batch.shareAdopted = target.checked;
    else if (target.dataset.batchSelect) updateBatchSelection(key, target.dataset.batchSelect, target.checked);
  });
  document.addEventListener('click', async (ev) => {
    const b = ev.target.closest('[data-do]');
    if (pmic) for (const menu of document.querySelectorAll('.pmic-more-menu[open]')) {
      if (b || !menu.contains(ev.target)) menu.open = false;
    }
    if (!b || b.disabled || b.dataset.busy || stopped) return;
    ev.preventDefault();
    if ((renderFailed || renderedEpoch !== projectEpoch) && $('content').contains(b)) return tell(projectHint);
    b.dataset.busy = '1';
    const operation = action(b.dataset.do, b.dataset.key || '', b);
    const current = guardUI();
    try {
      await operation;
    } catch (e) {
      if (current()) tell(e?.message || '操作未完成，请刷新后核对。');
    } finally {
      delete b.dataset.busy;
    }
  });
  $('project').onchange = async (ev) => {
    const next = ev.target.value;
    if (next === project()) return;
    if ($('captureForm')?.dataset.busy || $('preview')?.disabled) {
      ev.target.value = project();
      return toast('请等当前提交结束后再切换项目。');
    }
    ev.target.value = project();
    if (!canSwitch()) return;
    await refresh(next, true);
    // A completed, user-requested switch can leave focus on the native picker.
    ev.target.value = project();
  };
  $('panel').addEventListener('cancel', (ev) => {
    ev.preventDefault();
    if (companion) return closeSubPanel();
    if (discardPanel()) close();
  });
  window.addEventListener('pointerdown', () => { pointerDownActive = true; }, true);
  const releasePointer = () => { pointerDownActive = false; };
  window.addEventListener('pointerup', releasePointer, true);
  window.addEventListener('pointercancel', releasePointer, true);
  window.addEventListener('blur', releasePointer);
  document.addEventListener('focusout', () => {
    if (pendingRender && page === 'flow') setTimeout(() => {
      if (!pointerDownActive) flushFlowPendingRender();
    }, 150);
    if (pendingRender && !renderFailed && !viewing && !$('panel').open)
      setTimeout(() => {
        if (pendingRender && !renderFailed && !isWriting() && !document.activeElement?.matches('button,[role=button]')) render();
      }, 150);
  });
  function invalidateSession(cancelUploads = true) {
    sessionEpoch++;
    seq++;
    updating = 0;
    token = '';
    handshake = null;
    restoreProjectSurfaces();
    clearTimeout(pollHandle);
    cancelWatch();
    clearProjectTimers(cancelUploads);
  }
  function expireSession() {
    if (sessionExpired || stopped || locked) return;
    sessionExpired = true;
    invalidateSession();
    online(false, loginHint);
    tell(loginHint);
    if (viewing && $('shell').hidden) {
      const banner = document.createElement('div');
      banner.id = 'loginAlert';
      banner.className = 'alert';
      banner.setAttribute('role', 'alert');
      banner.textContent = loginHint;
      $('reviewPage').prepend(banner);
    }
  }
  function resumePolling() {
    resetBackoff();
    void refresh();
  }
  window.addEventListener('aw-locked', () => {
    locked = true;
    stopped = true;
    assistant?.lock();
    pendingRender = false;
    // Mask the entire workspace before navigation, including project names in the sidebar.
    document.body.hidden = true;
    invalidateSession();
    clearSensitiveInputs();
    closeDrawer(false, true);
    close();
    leaveReview();
    clearDrafts();
    $('panelBody')?.replaceChildren();
    $('content')?.replaceChildren();
  });
  window.addEventListener('aw-session-expired', expireSession);
  window.addEventListener('aw-session-renewed', () => {
    if (stopped || locked) return;
    invalidateSession(false);
    sessionExpired = false;
    $('loginAlert')?.remove();
    const status = document.querySelector('#reviewPage .cr-status');
    if (status?.textContent === loginHint) {
      status.textContent = '';
      status.hidden = true;
    }
    if ($('panelError')?.textContent === loginHint) $('panelError').textContent = '';
    if ($('toast').textContent === loginHint) $('toast').hidden = true;
    resumePolling();
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) resumePolling();
    else {
      clearTimeout(pollHandle);
      cancelWatch();
    }
  });
  window.addEventListener('online', resumePolling);
  window.addEventListener('beforeunload', (ev) => {
    if (!stopped && !locked && (hasDraft() || ($('panel').open && $('panelForm')?.dataset.busy))) {
      ev.preventDefault();
      ev.returnValue = '';
    }
  });
  const team = window.CoreCollab({
    $, h, field, option, btn, tag, note, empty, modal, close, toast, heading, mutation, refresh, clamp, titleLink,
    project, nav, render, uid, smallDate, reviews: () => reviewData.items, state: () => state,
    sandboxes: () => reviewData.sandboxes || [], api, openSketch, adoptSketch,
    openReview, startFlow, defaultTask, referenceKey, canSwitch, guardUI, cardAtRevision,
    pmic, isSpecBaselineCard, specEditorKinds, knowledgeKinds, baselineTags, reusableTags,
  });
  const assistant = pmic ? window.PmicAssistant({
    pmic, pmicModelText, relaySources, $, h, uid, toast, tell, modal, close, project, state: () => state, refresh, projectReadOnly, isWriting,
    getRun: (id) => get('run', { id }),
    openSignalFlowSynthesizer: (opts) => openSignalFlowModal(opts),
    openExternalLibrary: (opts) => openExternalLibraryModal(opts),
    registryScan,
    focusTeamItem: async ({ kind, id } = {}) => {
      if (id && kind === 'proposal') return proposalAction('teamProposalFocus', id);
      if (id && kind === 'takeover') return team.action('teamTakeoverFocus', id);
      if (id && kind === 'demand') return team.action('teamFocus', id);
      return nav('team');
    },
    nav: async (key) => !!(await nav(key)), onOpenCard: (id, rev) => openCard(id, rev),
    openCard: async (id, rev) => !!(await openCard(id, rev)),
    reusableTags, smallDate, reviews: () => reviewData, referenceKey, sandboxKey, canSwitch, boundToProject,
    api: ({ action, previewDigest, ...args }) => action === 'dispatch'
      ? post({ action, ...args, digest: previewDigest, confirmed: true }) : post({ action, ...args }),
    startFlow: (spec) => startFlow({ ...defaultTask(), ...spec }),
    recommendedBudget: (spec) => recommendedTaskBudget(spec, spec.budget || DEFAULT_CONTEXT_BUDGET),
    openModelRouting: () => modelRouting(),
    switchProject: async (pid) => {
      if (pid === project()) return true;
      if (ingestingOrCreating() || $('captureForm')?.dataset.busy || $('preview')?.disabled || !canSwitch()) return false;
      await refresh(pid, true);
      return pid === project() && !renderFailed;
    },
    openRunInFlow: async (runId, pid) => {
      if (pid !== project() || !run(runId)) return false;
      const pane = await nav('runs', { runId });
      return pid === project() && pane?.dataset?.runid === runId && pane.isConnected;
    },
  }) : null;
  if (pmic) {
    window.__awOpenSignalFlow = openSignalFlowModal;
    window.__awOpenExternalLibrary = openExternalLibraryModal;
  }
  refresh(firstKey(), true);
})();
