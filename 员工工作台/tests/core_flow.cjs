'use strict';
// Run via core_fixture.py only. Credentials enter this process through stdin, never argv or logs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { createHash } = require('node:crypto');
const path = require('node:path');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const config = JSON.parse(fs.readFileSync(0, 'utf8'));
const base = config.origin;
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(base));
const errors = [],
  actions = [];
let stage = '登录';
const clean = (value) =>
  String(value)
    .split(config.ticket)
    .join('[已隐藏]')
    .replace(/https?:\/\/[^\s"']+/gi, '[临时入口]')
    .replace(/[a-zA-Z0-9_-]{30,}/g, '[标识已隐藏]');
async function checkTheme(p) {
  stage = '外观主题';
  const current = () => p.evaluate(() => document.documentElement.dataset.theme);
  await p.emulateMedia({ colorScheme: 'dark' });
  await p.locator('html[data-theme=dark]').waitFor();
  await p.evaluate(() => {
    window.themeEvents = [];
    window.addEventListener('aw-themechange', () => window.themeEvents.push(document.documentElement.dataset.theme));
  });
  const settings = p.locator('#panelForm select[name=theme]');
  await p.locator('#routing').click();
  assert.equal(await settings.inputValue(), 'system');
  const dark = await p.evaluate(() => getComputedStyle(document.documentElement).backgroundColor);
  await settings.selectOption('light');
  assert.equal(await current(), 'light');
  assert.notEqual(await p.evaluate(() => getComputedStyle(document.documentElement).backgroundColor), dark);
  assert.equal(await p.evaluate(() => localStorage['aw.theme']), 'light');
  assert.deepEqual(await p.evaluate(() => window.themeEvents), ['light']);
  await p.keyboard.press('Escape');
  await p.locator('#panel').waitFor({ state: 'hidden' });
  await p.reload();
  await p.locator('#captureText').waitFor();
  assert.equal(await current(), 'light', '主题覆盖须跨刷新保留');
  await p.locator('#routing').click();
  await settings.selectOption('dark');
  await p.emulateMedia({ colorScheme: 'light' });
  assert.equal(await current(), 'dark');
  await settings.selectOption('system');
  assert.equal(await current(), 'light');
  await p.keyboard.press('Escape');
  await p.emulateMedia({ colorScheme: 'dark' });
  await p.locator('html[data-theme=dark]').waitFor();
  console.log('PASS 主题即时生效并通知画布，刷新后保留，恢复跟随系统后实时切换。');
}

async function checkTitle(input, max) {
  const counter = input.locator('..').locator('.aw-count');
  const count = (await input.inputValue()).length;
  assert.equal(await input.getAttribute('maxlength'), String(max));
  assert.match(await counter.innerText(), /建议.*48 字内/);
  assert((await counter.innerText()).includes(`当前 ${count} / 上限 ${max}`));
  assert(await input.evaluate((el) => el.validity.valid || (el.required && !el.value)), '标题建议不能阻止合法输入');
}

async function checkClamp(el, text, lines) {
  assert((await el.innerText()).includes(text), '折叠后必须保留原文');
  assert.equal(await el.evaluate((node) => getComputedStyle(node).webkitLineClamp), String(lines));
  const anchor = await el.evaluate((node) => node.matches('h3 > button')) ? el.locator('..') : el;
  const toggle = anchor.locator('xpath=following-sibling::*[1][self::button[@data-do="toggleClamp"]]');
  assert.equal(await toggle.getAttribute('type'), 'button');
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(await toggle.getAttribute('aria-controls'), await el.getAttribute('id'));
  assert.equal(await toggle.innerText(), '展开全文');
  assert(await toggle.getAttribute('data-clamp-key'));
  return toggle;
}

async function checkTeamPrefill(p, demand, fit) {
  stage = '协同长文、预填超限与切换路径';
  const tile = p.locator('[data-demand="' + demand.id + '"]');
  const latest = demand.comments.at(-1).note;
  for (const [text, lines] of [[demand.title, 2], [demand.body, 4], [demand.acceptance, 3], [latest, 3]]) {
    await checkClamp(tile.locator('.aw-clamp').filter({ hasText: text }), text, lines);
  }
  await p.locator('[data-do=teamNew]').click();
  const title = p.locator('#panelForm [name=title]');
  await checkTitle(title, 160);
  await title.fill('核对'.repeat(28));
  await checkTitle(title, 160);
  p.once('dialog', (d) => d.accept());
  await p.keyboard.press('Escape');
  await p.locator('#panel').waitFor({ state: 'hidden' });

  await tile.locator('[data-do=teamAI]').click();
  const form = p.locator('#flowForm'), task = form.locator('[name=task]');
  const counter = task.locator('..').locator('.aw-count');
  const prefill = await task.inputValue();
  assert(prefill.length > 12000 && prefill.includes(demand.body) && prefill.includes(latest) && prefill.endsWith(demand.acceptance));
  // The 48th glyph in the reference title is a surrogate pair at the old slice boundary.
  assert((await form.locator('.sourceList').allTextContents()).join('').includes('字'.repeat(47) + '🧪…'));
  const before = actions.length;
  for (const [flow, max] of [['design', 12000], ['distill', 4000], ['design', 12000]]) {
    await form.locator('[name=flow][value=' + flow + ']').check();
    assert.equal(await task.inputValue(), prefill, '切换路径不能丢失原文');
    assert.equal(await task.getAttribute('maxlength'), String(max));
    assert((await counter.innerText()).includes(`当前 ${prefill.length} / 上限 ${max}（超出 ${prefill.length - max} 字，请精简后再预览）`));
    await form.locator('#preview').click();
    assert(await task.evaluate((el) => el === document.activeElement), '超限时应定位到任务框');
  }
  await task.fill('精简后的需求');
  assert.match(await counter.innerText(), /当前 6 \/ 上限 12000/);
  assert.doesNotMatch(await counter.innerText(), /超出/);
  await form.locator('[name=flow][value=distill]').check();
  const accept = form.locator('[name=accept]');
  assert.equal(await accept.getAttribute('maxlength'), '1500');
  assert.equal(await accept.inputValue(), demand.acceptance);
  await form.locator('#preview').click();
  assert(await accept.evaluate((el) => el === document.activeElement), '回验条件超过切换后的上限时也应定位');
  await form.locator('[name=flow][value=design]').check();
  assert.equal(await accept.getAttribute('maxlength'), '2000');
  assert.equal(await form.locator('.aw-count.is-over').count(), 0);
  assert.equal(actions.length, before, '超限任务不应向服务请求预览');
  await fit();
  console.log('PASS 协同长文折叠，标题计数与字素安全短摘，预填完整保留，切换路径实时更新上限，超限定位且不提交。');
}

// Keep the simulated collaboration and planning API in its own tab, outside the five-job audit.
async function checkPlanAndSandbox(ctx, live, preview) {
  stage = '从同事只读电路派生后仿沙盒';
  const p = await ctx.newPage(), L = (sel) => p.locator(sel);
  p.on('pageerror', (error) => errors.push(error.name));
  p.setDefaultTimeout(6500);
  const nav = (key) => L('#nav [data-key=' + key + ']').click();
  const panel = (name) => L('#panel[open] #panelForm [name=' + name + ']');
  const projectId = live.project.id, rule = live.cards.find((c) => c.origin === 'worker');
  const excluded = { ...rule, id: 'K-excluded', code: 'K999', title: '仅供本机核对' };
  const room = { ...live.collab, enabled: true, online: true, memberId: 'layout', demands: [], conflicts: [],
    members: [{ memberId: 'layout', name: '林工', domains: ['layout'], online: true },
      { memberId: 'owner', name: '陈工', domains: ['circuit'], online: true }] };
  const wave = (peak) => ({ count: 3, t: [0, 1, 2], unit: 'us',
    series: [{ name: 'OUT', unit: 'V', values: [0, peak, 48] }] });
  const baseline = { id: 'D-1', rev: 2, major: 1, sha: 'a'.repeat(64), state: 'approved', projectId,
    isCurrent: true, shared: true, origin: 'peer', domain: 'circuit', ownerId: 'owner', ownerName: '陈工',
    subject: '电路', title: '补偿电路', summary: '前仿基线', feedback: [], parameters: { VIN: '50 V' },
    changes: [{ name: 'Cc', before: '1', after: '2', unit: 'pF', why: '补偿' }],
    checks: [{ name: '启动过冲', status: 'passed', detail: '前仿 51 V' }],
    geometry: { schema: 'aw.design.geometry.v1', wave: wave(51), layout: { bbox: [0, 0, 50, 40],
      shapes: [{ type: 'rect', id: 'M1-1', layer: 'M1', bbox: [5, 5, 20, 20] }] } } };
  const postWave = wave(49), csv = 'time [us],OUT [V]\n0,0\n1,49\n2,48';
  const revisedCsv = csv.replace('1,49', '1,48.5');
  const basis = ['S-1', 1, 'b'.repeat(64), 'sandbox'].join('|');
  const plan = { flow: 'design', task: '排查后仿启动过冲', accept: '对照前仿波形', researcher: 'research',
    workers: ['design', 'layout'], tags: ['后仿', '过冲'], include: [rule.id], basis };
  const requests = [];
  let sandbox, candidate, release;
  let pending = new Promise((resolve) => { release = resolve; });
  await p.route('**/api/core*', async (route) => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== base || url.pathname !== '/api/core') return route.fallback();
    const reply = (json) => route.fulfill({ json });
    const drawings = [baseline, candidate].filter(Boolean);
    const local = sandbox && room.memberId === 'layout' ? [sandbox] : [];
    const summary = ({ geometry, ...doc }) => ({ ...doc, hasGeometry: !!geometry });
    const id = url.searchParams.get('id');
    switch (url.searchParams.get('read')) {
      case 'state': return route.fulfill({ json: { ...live, cards: [...live.cards, excluded], runs: [], collab: room },
        headers: { 'X-AW-Token': 'isolated' } });
      case 'reviews': return reply({ items: drawings.map(summary), sandboxes: local.map(summary), scratch: {} });
      case 'review': return reply([...drawings, ...local].find((d) => d.id === id));
      case 'demandSketch': return reply({ ...sandbox, state: 'sketch', origin: 'peer' });
    }
    if (request.method() !== 'POST') return route.fallback();
    const body = request.postDataJSON();
    requests.push(body);
    switch (body.action) {
      case 'wave': return reply({ wave: body.text === revisedCsv ? wave(48.5) : postWave,
        receipt: { id: 'CSV-1', releasedBytes: body.text.length } });
      case 'stageSandbox':
        sandbox = { ...body.proposal, projectId, id: 'S-1', rev: 1, sha: 'b'.repeat(64), state: 'sandbox' };
        return reply({ id: sandbox.id, rev: 1 });
      case 'planTask':
        await pending;
        // Simulate a suggestion that conflicts with a manual exclusion.
        if (body.tweak) return reply({ source: 'template', plan: { ...plan,
          include: [...plan.include, excluded.id], accept: plan.accept + '，' + body.tweak } });
        return reply({ source: 'ai', engine: '样本引擎', plan, rationale: '结合补偿参数', warning: '核实模型角' });
      case 'preview':
        return reply({ ...preview, task: body.spec.task, steps: preview.steps.map((step, i) =>
          ({ ...step, worker: [plan.researcher, ...plan.workers, 'tech_challenge', 'knowledge'][i] })) });
      case 'collabCoSync':
        // Show the received sketch from the circuit owner's point of view.
        room.memberId = 'owner';
        baseline.origin = 'local';
        room.demands.push({ ...body.demand, id: 'DMD-1', code: '需求-1', comments: [], anchors: [],
          state: 'accepted', fromName: '林工', proposalSketch: summary(sandbox) });
        return reply({ ok: true });
      case 'stage':
        // Keep the proposal open to test resubmission with just the waveform replaced.
        if (requests.filter((r) => r.action === 'stage').length === 1)
          return route.fulfill({ status: 400, json: { error: '模拟复核要求补传波形' } });
        candidate = { ...body.proposal, id: 'D-2', projectId, rev: 1, sha: 'c'.repeat(64), feedback: [],
          state: 'proposed', ownerId: 'owner', origin: 'local', isCurrent: false };
        return reply({ id: candidate.id, rev: 1 });
      default: errors.push('意外的沙盒用例写入 ' + body.action); return route.abort();
    }
  });
  await p.goto(base + '/');
  await nav('review');
  const tile = L('[data-review=D-1]');
  await L('[data-do=newSandbox]').click();
  assert.equal(await L('#rows-checks [data-row]').count(), 0);
  await L('#panel [data-do=close]').first().click();
  await tile.locator('[data-do=forkSandbox]').click();
  assert.equal(await panel('title').inputValue(), baseline.title + ' · 本机微调与独立验证');
  assert(await panel('keepDrawings').isChecked());
  assert(await L('#panelForm').evaluate((f) => f.checkValidity()), '仅上传 CSV 时无须为未改参数和待核项填写理由');
  await L('#panel [data-do=close]').first().click();
  await tile.locator('[data-do=reviewOpen]').last().click();
  await L('.cr-rail [data-review=forkSandbox]').click();
  assert.equal(await panel('domain').inputValue(), baseline.domain);
  assert.equal(await panel('subject').inputValue(), baseline.subject);
  assert.match(await panel('summary').inputValue(), /电路 V1 r2/);
  assert(await panel('keepDrawings').isChecked());
  assert.equal(await panel('before').inputValue(), '2');
  assert.equal(await panel('after').inputValue(), '2');
  assert.equal(await panel('status').inputValue(), 'unverified');
  assert.equal(await panel('detail').inputValue(), '');
  await panel('after').fill('3');
  assert(await panel('why').evaluate((el) => el.required));
  await panel('why').fill('抑制过冲');
  await panel('status').selectOption('passed');
  assert(await panel('detail').evaluate((el) => el.required));
  await panel('detail').fill('后仿 49 V');
  await L('[data-do=addRow][data-key=checks]').click();
  const row = L('#rows-checks [data-row=checks]').last();
  await row.locator('[name=name]').fill('LVS');
  await row.locator('[name=detail]').fill('待复验');
  await panel('waveFile').setInputFiles({ name: 'post.csv', mimeType: 'text/csv', buffer: Buffer.from(csv) });
  await L('#confirmAction').click();
  await L('.cr-sandboxCompare .ci-wave').waitFor();
  assert.deepEqual(requests.map((r) => r.action), ['wave', 'stageSandbox']);
  assert.equal(requests[0].text, csv);
  assert.equal(sandbox.baseHash, baseline.sha);
  assert.equal(sandbox.basisSha, baseline.sha);
  assert.deepEqual(sandbox.parameters, baseline.parameters);
  assert.deepEqual(sandbox.geometry, { ...baseline.geometry, wave: postWave });
  assert.deepEqual(sandbox.checks, [{ name: '启动过冲', status: 'passed', detail: '后仿 49 V' },
    { name: 'LVS', status: 'unverified', detail: '待复验' }]);
  await L('.cr-header [data-review=close]').click();
  await L('[data-sandbox=S-1]').waitFor();
  console.log('PASS 只读电路 V1 派生本机沙盒，重置旧结论，保留基线参数与图纸，附新波形和两条独立验证记录。');

  stage = 'AI 整理、人工修补与工作包预览';
  await nav('flow');
  const form = L('#flowForm'), field = (name) => form.locator('[name=' + name + ']');
  const button = form.locator('#planComposer #draftPlanBtn'), idea = '后仿启动过冲偏大，请排查';
  assert.equal(await button.innerText(), 'AI 整理细节方案');
  await L('#roughIdea').fill(idea);
  assert(await p.evaluate(() => window.__awHasDraft()), '只填大概想法也要保护草稿');
  await nav('home');
  await nav('flow');
  assert.equal(await L('#roughIdea').inputValue(), idea);
  await form.locator('[name=flow][value=technical]').check();
  await button.click();
  try {
    await button.filter({ hasText: '正在结合项目目标与现行知识整理细节方案' }).waitFor();
    assert(await button.isDisabled());
  } finally {
    release();
  }
  await L('#planSummary').filter({ hasText: '结合补偿参数' }).waitFor();
  assert.deepEqual(requests.at(-1), { action: 'planTask', projectId, idea });
  assert.match(await L('#planSummary').innerText(), /样本引擎[\s\S]*核实模型角[\s\S]*预览各岗工作包/);
  assert.equal(await button.innerText(), 'AI 按想法重新整理 / 修补方案');
  assert(await form.locator('[name=flow][value=design]').isChecked());
  for (const name of ['task', 'accept', 'researcher', 'basis']) assert.equal(await field(name).inputValue(), plan[name]);
  assert.match(await field('basis').locator('option:checked').innerText(), /本机验证\/微调沙盒.*电路.*r1/);
  assert.deepEqual((await field('tags').inputValue()).split(/[,，]\s*/), plan.tags);
  assert.equal(await form.locator('[data-policy="' + rule.id + '"]').inputValue(), 'include');
  assert.deepEqual(await form.locator('[name=workers]:checked').evaluateAll((els) => els.map((el) => el.value)), plan.workers);
  assert.match(await L('#graphPreview').innerText(), /版图/);
  assert((await field('task').locator('..').locator('.aw-count').innerText()).includes('当前 ' + plan.task.length + ' /'));
  const tweak = '补充低温回验', patched = plan.task + '，增加 -40°C 验证';
  const policy = form.locator('[data-policy="' + excluded.id + '"]');
  await policy.selectOption('exclude');
  await L('#planTweak').fill(tweak);
  await button.click();
  await L('#planSummary').filter({ hasText: '离线模板草稿' }).waitFor();
  const { flow, task, accept, researcher, workers } = plan;
  assert.deepEqual(requests.at(-1), { action: 'planTask', projectId, idea, tweak, basis,
    include: plan.include, exclude: [excluded.id],
    current: { flow, task, accept, researcher, workers } });
  assert.equal(await policy.inputValue(), 'exclude', '整理方案不能覆盖手动排除的卡片');
  assert.equal(await field('accept').inputValue(), plan.accept + '，' + tweak);
  pending = new Promise((resolve) => { release = resolve; });
  await L('#planTweak').press('Enter');
  try {
    assert(await button.isDisabled());
    await field('task').fill(patched);
  } finally {
    release();
  }
  await L('#draftPlanBtn:enabled').waitFor();
  assert.equal(await field('task').inputValue(), patched, '迟到方案不能覆盖手动修补');
  await L('#preview').click();
  await L('#panel[open] [data-preview-worker=layout]').waitFor();
  const spec = requests.at(-1).spec;
  assert.equal(spec.task, patched);
  assert.deepEqual(spec.include, plan.include);
  assert.deepEqual(spec.exclude, [excluded.id]);
  assert.equal(spec.basis, plan.basis);
  assert.deepEqual(spec.workers, plan.workers);
  for (const name of ['roughIdea', 'planTweak']) assert(!Object.hasOwn(spec, name));
  assert(!requests.some((r) => r.action === 'dispatch'));
  await L('#panel [data-do=close]').first().click();
  await nav('home');
  await nav('flow');
  assert.equal(await field('task').inputValue(), patched);
  assert.equal(await L('#planTweak').inputValue(), tweak);
  assert.equal(await field('basis').inputValue(), basis);
  assert.doesNotMatch(await field('basis').locator('option:checked').innerText(), /原材料已经变化/);
  console.log('PASS 模拟 AI 整理后回填岗位、任务、验收、知识和沙盒依据，手动修补后预览，想法与意见不进入派工字段。');

  stage = '随单回传后由负责人明确采纳附件';
  await nav('review');
  await L('[data-sandbox=S-1] [data-do=teamCoSync]').click();
  await panel('targetMaterial').selectOption(baseline.id);
  await L('#confirmAction').click();
  await L('[data-do=teamAdoptSketch]').click();
  assert.equal(requests.at(-1).sandboxSha, sandbox.sha);
  assert.equal(await panel('after').inputValue(), '3');
  assert.deepEqual(await panel('detail').evaluateAll((els) => els.map((el) => el.value)), sandbox.checks.map((c) => c.detail));
  assert(!(await panel('adoptSketchGeometry').isChecked()));
  await panel('adoptSketchGeometry').check();
  await panel('attested').check();
  await L('#confirmAction').click();
  await L('#panelError').filter({ hasText: '模拟复核要求补传波形' }).waitFor();
  const adopted = requests.at(-1).proposal;
  for (const key of ['parameters', 'changes', 'checks', 'geometry']) assert.deepEqual(adopted[key], sandbox[key], key);
  await panel('waveFile').setInputFiles({ name: 'retest.csv', mimeType: 'text/csv', buffer: Buffer.from(revisedCsv) });
  await panel('detail').first().fill('后仿 48.5 V');
  assert(!(await panel('attested').isChecked()));
  await panel('attested').check();
  await L('#confirmAction').click();
  await L('.cr-rail [data-review=approve]').waitFor();
  assert.equal(requests.at(-1).action, 'stage');
  assert.equal(candidate.baseHash, baseline.sha);
  assert.deepEqual(candidate.geometry, { ...sandbox.geometry, wave: wave(48.5) });
  assert.equal(candidate.checks[0].detail, '后仿 48.5 V');
  await p.close();
  console.log('PASS 模拟联合同步后，负责人显式勾选采纳微调参数、后仿记录和附件，补传 CSV 后保留图纸并替换波形。');
}

// Exercise both libraries and room roles in a separate tab. No simulated write reaches the fixture.
async function checkKnowledgeTiers(ctx, live) {
  stage = '本人知识与项目知识分类';
  const p = await ctx.newPage(), L = (sel) => p.locator(sel);
  const nav = (key) => L('#nav [data-key=' + key + ']').click();
  const field = (name) => L('#panel[open] [name=' + name + ']');
  const library = (value) => field('library').and(L('[value=' + value + ']'));
  const filter = (key) => L('[data-do=libFilter][data-key=' + key + ']');
  const tile = (code) => L('#tiles article[data-card]').filter({ hasText: code });
  const projectId = live.project.id, writes = [];
  const room = { ...live.collab, enabled: false, online: true, memberId: 'owner', isHost: true, tick: '',
    demands: [], conflicts: [], cardProposals: [], members: [
      { memberId: 'owner', name: '周工', domains: ['circuit'], online: true },
      { memberId: 'layout', name: '叶工', domains: ['layout'], online: true },
      { memberId: 'arch', name: '陈工', domains: ['architecture'], online: true },
    ] };
  const rule = { id: 'K-rule', code: 'K001', rev: 3, kind: 'rule', title: '启动峰值', body: '峰值不高于 1.3 V',
    tags: [], refs: [], scope: '常温', source: '验证单', state: 'active', origin: 'human', library: 'project' };
  const cards = [rule], target = { id: rule.id, code: rule.code, rev: rule.rev };
  const issue = '启动峰值上限不同', questions = ['请列出温度范围及例外工况。'];
  const merged = { title: 'VREF 启动峰值上限', body: '常温 1.3 V，低温 1.4 V', scope: '25°C 与 -40°C', tags: ['启动', '低温'] };
  const personal = { title: '低温启动', body: '启动时 VREF 峰值可达 1.4 V', scope: '低温', source: '验证单 A' };
  let analysis = { ok: true, source: 'ai', engine: '样本引擎', verdict: 'clean',
    suggestedKind: 'lesson', suggestedLibrary: 'personal', libraryReason: '可跨项目复用', suggestedTags: ['上电'],
    suggestedTitle: personal.title, suggestedScope: personal.scope, questions: [], conflicts: [], combined: null };
  await p.route('**/api/core*', (route) => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== base || url.pathname !== '/api/core') return route.fallback();
    const reply = (json) => route.fulfill({ json });
    const params = url.searchParams;
    switch (params.get('read')) {
      case 'state':
        return route.fulfill({ json: { ...live, runs: [], collab: room,
          cards: cards.map(({ body, ...c }) => ({ ...c, excerpt: body.slice(0, 4) })) },
          headers: { 'X-AW-Token': 'isolated' } });
      case 'reviews': return reply({ items: [], sandboxes: [], scratch: {} });
      case 'history': return reply({ history: [cards.find((c) => c.id === params.get('id'))], impact: [], affected: [] });
      case 'search': return reply({ ids: cards.filter((c) => c.code.toLowerCase().includes(params.get('q'))).map((c) => c.id) });
    }
    if (req.method() !== 'POST') return route.fallback();
    const data = req.postDataJSON();
    writes.push(data);
    switch (data.action) {
      case 'analyzeKnowledge': return reply(analysis);
      case 'capture': {
        const code = data.library === 'personal' ? 'M001' : 'K002';
        const card = { ...data, code, id: code + '-id', rev: 1, origin: 'human' };
        cards.push(card);
        return reply({ id: card.id, rev: 1 });
      }
      case 'revise':
        Object.assign(cards.find((c) => c.id === data.id), data, { rev: data.rev + 1 });
        return reply({ id: data.id, rev: data.rev + 1 });
      case 'proposeCard': {
        const detail = data.op === 'revise';
        const proposal = { ...data, id: data.op + 'Proposal', lastEventId: data.op + '-v1', fromMemberId: 'layout', fromDomain: 'layout',
          fromName: '叶工', targetCode: data.targetId ? target.code : '', state: detail ? 'needs_detail' : 'pending',
          audit: detail ? { verdict: 'conflict', summary: issue, questions, related: [target] } : { verdict: 'clean' } };
        room.cardProposals.push(proposal);
        return reply({ id: proposal.id, state: proposal.state });
      }
      case 'supplementCardProposal':
        Object.assign(room.cardProposals.find((item) => item.id === data.id),
          { state: 'pending', lastEventId: 'revise-v2', audit: { verdict: 'clear', summary: '已明确低温范围' } });
        return reply({ id: data.id, state: 'pending' });
      case 'decideCardProposal':
        room.cardProposals.find((item) => item.id === data.id).state = 'approved';
        return reply({ id: data.id, state: 'approved' });
      default: errors.push('意外的知识库测试写入 ' + data.action); return route.abort();
    }
  });
  const save = async (action) => {
    const count = writes.length;
    await L('#confirmAction').click();
    await L('#panel').waitFor({ state: 'hidden' });
    assert.equal(writes.length, count + 1);
    const data = writes.at(-1);
    assert.equal(data.action, action);
    assert.equal(data.projectId, projectId);
    return data;
  };
  const fit = async () => {
    for (const colorScheme of ['light', 'dark']) {
      await p.emulateMedia({ colorScheme });
      await L('html[data-theme=' + colorScheme + ']').waitFor();
      for (const width of [320, 390, 768, 1440, 1920]) {
        await p.setViewportSize({ width, height: 900 });
        const overflow = await p.evaluate(() => [...document.querySelectorAll(
          'html, #shell, #content, #tiles, #tiles article, [data-proposal], #panel[open], #panel[open] .inside, #cardAuditBox',
        )].filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map((el) => [el.id || el.className, el.clientWidth, el.scrollWidth]));
        assert.deepEqual(overflow, [], stage + ' ' + colorScheme + ' ' + width + 'px ' + JSON.stringify(overflow));
      }
    }
  };
  await p.goto(base + '/');
  await nav('memory');
  await L('[data-do=newCard]').click();
  assert(await library('project').isChecked());
  assert.equal(await field('shared').count(), 0);
  await p.keyboard.press('Escape');
  await L('[data-do=newPersonalCard]').click();
  assert(await library('personal').isChecked());
  for (const [key, value] of Object.entries(personal)) await field(key).fill(value);
  const audit = L('#cardAuditBox[role=status]');
  await L('#auditCardBtn[data-do=auditCard]').click();
  await audit.filter({ hasText: '查重通过' }).waitFor();
  assert.deepEqual(writes.at(-1), { action: 'analyzeKnowledge', projectId, ...personal, library: 'personal', kind: 'note', tags: [] });
  await audit.locator('[data-do=applyAuditMeta]').click();
  assert.equal(await field('kind').inputValue(), 'lesson');
  assert.equal(await field('tags').inputValue(), '上电');
  const mine = await save('capture');
  assert.equal(mine.library, 'personal');
  assert(!Object.hasOwn(mine, 'shared'));
  await tile('M001').filter({ hasText: '本人知识' }).waitFor();
  await tile('K001').filter({ hasText: '项目知识' }).waitFor();
  assert.match(await filter('all').innerText(), /全部.*2/);
  await filter('project').click();
  assert.equal(await tile('M001').count(), 0);
  await tile('K001').waitFor();
  await filter('personal').click();
  assert.equal(await tile('K001').count(), 0);
  await tile('M001').waitFor();
  await L('[data-do=filter][data-key=active]').click();
  assert.equal(await tile('M001').count(), 0);
  await L('[data-do=filter][data-key=all]').click();
  await tile('M001').waitFor();
  await L('#lookup').fill('K001');
  await tile('M001').waitFor({ state: 'detached' });
  assert.equal(await tile('K001').count(), 0);
  await filter('all').click();
  await tile('K001').waitFor();
  assert.equal(await tile('M001').count(), 0);

  stage = '团队项目查重、冲突追问与结合升版';
  room.enabled = true;
  rule.shared = true;
  cards.push({ ...rule, id: 'K-local', code: 'K003', title: '本机上游', shared: false });
  await p.reload();
  await nav('memory');
  await L('[data-do=newCard]').click();
  assert(await field('shared').isChecked());
  await library('personal').check();
  assert(!(await field('shared').isVisible()));
  await library('project').check();
  assert(await field('shared').isChecked());
  await field('title').fill('表计核对要求');
  await field('body').fill('用外部表计复核');
  await field('active').check();
  const direct = await save('capture');
  assert.equal(direct.shared, true);
  assert(!Object.hasOwn(direct, 'library') && !Object.hasOwn(direct, 'autoShareRefs'));
  await tile('K002').waitFor();
  await tile('K002').locator('h3 [data-do=card]').click();
  await L('#panel [data-do=edit]').click();
  await field('reason').fill('补入已核实的上游依据');
  await L('#panel details summary').click();
  await field('ref').and(L('[value=K-local]')).check();
  const linked = await save('revise');
  assert.deepEqual(linked.refs, [{ id: 'K-local', rev: 3 }]);
  assert.equal(linked.autoShareRefs, true);
  await tile('M001').locator('[data-do=promoteCard]').click();
  assert(await library('project').isChecked());
  for (const [key, value] of Object.entries(personal)) {
    const expectedValue = key === 'source' ? `${value}\n源自本人知识 M001@r1` : value;
    assert.equal(await field(key).inputValue(), expectedValue);
  }
  analysis = { ...analysis, verdict: 'conflict', suggestedLibrary: 'project', libraryReason: '本项目低温指标', questions,
    conflicts: [{ id: rule.id, code: rule.code, title: rule.title, kind: rule.kind, issue, requiredDetail: '温度范围' }] };
  await L('#auditCardBtn').click();
  await audit.filter({ hasText: questions[0] }).waitFor();
  assert((await audit.innerText()).includes(issue));
  assert.match(await audit.innerText(), /K001/);
  assert.equal(writes.at(-1).library, 'project');
  assert(!Object.hasOwn(writes.at(-1), 'targetId'));
  await fit();
  await audit.locator('[data-do=focusAuditScope]').click();
  assert(await field('scope').evaluate((el) => document.activeElement === el));
  await field('scope').fill('-40°C');
  assert(await field('active').isDisabled() && !(await field('active').isChecked()));
  if (await field('shared').count()) assert(await field('shared').isDisabled() && !(await field('shared').isChecked()));
  analysis = { ...analysis, verdict: 'merge', conflicts: [], questions: [], combined: { ...merged, targetId: target.id,
    targetCode: target.code, targetRev: target.rev, summary: '保留常温限值，补充低温条件' } };
  await L('#auditCardBtn').click();
  await audit.filter({ hasText: merged.body }).waitFor();
  await fit();
  await audit.locator('[data-do=applyAuditMerge]').filter({ hasText: 'K001' }).click();
  for (const key of ['title', 'body', 'scope']) assert.equal(await field(key).inputValue(), merged[key]);
  assert.deepEqual((await field('tags').inputValue()).split(/[,，]\s*/), merged.tags);
  await field('reason').fill('实测区分两种工况');
  await field('active').check();
  const revision = await save('revise');
  assert.equal(revision.id, target.id);
  assert.equal(revision.rev, target.rev);
  assert.equal(revision.body, merged.body);
  assert(!Object.hasOwn(revision, 'library') && !Object.hasOwn(revision, 'autoShareRefs'));
  await tile('K001').filter({ hasText: 'R4' }).waitFor();
  await tile('M001').filter({ hasText: 'R1' }).waitFor();
  console.log('PASS 本人知识独立保存和筛选，转入项目保留本人原卡，模拟 AI 查重、冲突与融合方案，K001 同号升版。');

  stage = '成员提报与补充细节收件箱';
  Object.assign(room, { isHost: false, memberId: 'layout' });
  await p.reload();
  await nav('memory');
  await tile('M001').locator('h3 [data-do=card]').click();
  await L('#panel [data-do=retire]').waitFor();
  await L('#panel [data-do=edit]').click();
  assert(!(await field('shared').isVisible()));
  await field('reason').fill('更新本人核对凭据');
  await field('source').fill('验证单 B');
  await field('active').check();
  const personalRevision = await save('revise');
  assert.equal(personalRevision.id, 'M001-id');
  assert.equal(personalRevision.library, 'personal');
  assert(!Object.hasOwn(personalRevision, 'shared') && !Object.hasOwn(personalRevision, 'autoShareRefs'));
  await tile('M001').filter({ hasText: 'R2' }).waitFor();
  await L('[data-do=newCard]').click();
  await field('title').fill('补充版图规范');
  await field('body').fill('核对走线间距');
  await field('active').check();
  const created = await save('proposeCard');
  assert.equal(created.op, 'create');
  assert(!Object.hasOwn(created, 'targetId') && !Object.hasOwn(created, 'baseRev'));
  assert.deepEqual(created.card, { kind: 'note', title: '补充版图规范', body: '核对走线间距',
    scope: '', source: '', tags: [], refs: [], pinned: false });
  await L('#toast').filter({ hasText: '已通过初步查重' }).waitFor();
  await L('[data-do=newCard]').click();
  await field('body').fill('补充低温负载测量条件');
  analysis.combined.targetRev = rule.rev;
  await L('#auditCardBtn').click();
  await audit.locator('[data-do=applyAuditMerge]').click();
  const merge = await save('proposeCard');
  assert.equal(merge.op, 'merge');
  assert.equal(merge.targetId, rule.id);
  assert.equal(merge.baseRev, 4);
  assert.equal(merge.card.body, merged.body);
  await tile('K001').locator('h3 [data-do=card]').click();
  await L('#panel [data-do=proposeCardRetire]').click();
  await field('reason').fill('规范已替换');
  const retirement = await save('proposeCard');
  assert.equal(retirement.op, 'retire');
  assert.equal(retirement.targetId, rule.id);
  assert.equal(retirement.baseRev, 4);
  assert(!Object.hasOwn(retirement, 'card'));
  await tile('K001').locator('h3 [data-do=card]').click();
  await L('#panel [data-do=proposeCardRetire]').waitFor();
  assert.equal(await L('#panel [data-do=edit], #panel [data-do=retire]').count(), 0);
  await L('#panel [data-do=proposeCardEdit]').click();
  await field('body').fill('启动峰值可达 1.5 V');
  await field('reason').fill('补充新负载');
  const proposed = await save('proposeCard');
  assert.equal(proposed.op, 'revise');
  assert.equal(proposed.targetId, rule.id);
  assert.equal(proposed.baseRev, 4);
  assert.equal(proposed.card.body, '启动峰值可达 1.5 V');
  assert.equal(proposed.reason, '补充新负载');
  const pending = L('[data-proposal=reviseProposal]');
  await pending.filter({ hasText: '需你补充细节' }).waitFor();
  assert.match(await pending.innerText(), /K001/);
  assert((await pending.innerText()).includes(questions[0]));
  await fit();
  await nav('home');
  await L('#inbox').filter({ hasText: '需补充知识细节' }).waitFor();
  await L('#inbox [data-do=teamProposalFocus][data-key=reviseProposal]').first().click();
  await pending.locator('[data-do=teamProposalSupplement][data-key=reviseProposal]').click();
  await L('#panel [data-target-preview]').filter({ hasText: rule.body }).waitFor();
  await field('scope').fill('-40°C，输出负载 2 mA');
  await field('note').fill('实测 -40°C，输出负载 2 mA');
  const supplement = await save('supplementCardProposal');
  assert.equal(supplement.id, 'reviseProposal');
  assert.equal(supplement.expectedLastEventId, 'revise-v1');
  assert.equal(supplement.card.scope, '-40°C，输出负载 2 mA');
  assert.equal(supplement.note, '实测 -40°C，输出负载 2 mA');
  room.memberId = 'arch';
  await p.reload();
  await L('#inbox').filter({ hasText: '待合入项目知识' }).waitFor();
  await nav('memory');
  await pending.filter({ hasText: '叶工' }).waitFor();
  await L('[data-proposal=retireProposal]').getByRole('button', { name: '批准撤回并同步全员' }).waitFor();
  for (const name of ['批准结合入库并同步全员', '通知上传者补充细节', '暂不采纳'])
    await pending.getByRole('button', { name }).waitFor();
  await pending.getByRole('button', { name: '批准结合入库并同步全员' }).click();
  await L('#panel [data-target-preview]').filter({ hasText: rule.body }).waitFor();
  const approval = await save('decideCardProposal');
  assert.equal(approval.expectedLastEventId, 'revise-v2');
  assert.equal(approval.decision, 'approve');
  assert.equal(approval.id, 'reviseProposal');
  assert.equal(approval.mergeTargetId, rule.id);
  assert.equal(approval.mergeTargetRev, 4);
  await pending.waitFor({ state: 'detached' });
  await p.close();
  console.log('PASS 模拟普通成员修订提案与需补充细节待办，收件箱直达，深浅主题 320 至 1920px 无横向溢出。');
}

// Exercise concurrent states without starting more workers or writing synthetic records to the fixture.
async function checkDashboard(p, live, fit) {
  stage = '多轮工作主控台';
  const L = (sel) => p.locator(sel);
  const first = live.runs[0], rule = live.cards.find((c) => c.origin === 'human');
  const candidate = live.cards.find((c) => c.origin === 'worker');
  const step = (id, state, extra) => ({ ...first.steps[0], id, state, ...extra });
  const question = { question: '核对低温和常温的负载范围。'.repeat(20) + '应选择哪组条件？',
    why: '核对边界与回验条件。'.repeat(35),
    options: [{ id: 'A', label: '低温', tradeoff: '较慢' }, { id: 'B', label: '常温', tradeoff: '较快' }] };
  const demand = {
    id: 'D3', code: '协同-3', fromName: '林工', fromDomain: 'layout', toDomain: 'circuit',
    state: 'accepted', title: '复核跨域接口'.repeat(20), anchors: [],
    body: '接手后核对输入。'.repeat(660), acceptance: '回验。'.repeat(600),
    comments: [1, 2, 3].map((i) => ({ name: '林工', op: 'supplement', note: i + '补充条件。'.repeat(380) })),
  };
  const takeoverNote = '申请接手该模块的核对工作。'.repeat(20);
  const staleTitle = '核对间距'.repeat(38), staleReason = '工作规范已更新。'.repeat(40);
  const cardBody = '保留整段原始判断和条件。'.repeat(60);
  const longError = '当前服务不支持此操作 ' + 'ERROR_'.repeat(180) + '请核对记录。';
  const active = [
    { ...first, id: 'one', task: '启动条件', stale: false, state: 'asking', done: 1, steps: [
      step('A1', 'done'), step('A2', 'asking', { pendingChoice: question }), step('A3', 'queued'),
    ] },
    { ...first, id: 'two', task: '负载验证', stale: false, state: 'running', done: 0, steps: [
      step('B1', 'running', { live: '正在核对峰值', resolvedModel: { provider: 'codex', model: 'sample-model' } }),
      step('B2', 'waiting'),
    ] },
  ];
  const members = [
    { memberId: 'self', name: '陈工', domains: ['circuit'], online: true },
    { memberId: 'host', name: '何工', domains: ['architecture'], online: true, isHost: true },
    { memberId: 'other', name: '林工', domains: ['layout'], online: true },
    { memberId: 'away', name: '周工', domains: ['verification'], online: false },
  ];
  const second = { ...live.project, id: 'P-second', name: '另一隔离项目' };
  const state = { ...live, projects: [...live.projects, second], runs: [...active, first, { ...first, id: 'bad', state: 'failed', stale: false,
    steps: [step('C1', 'failed')] }], cards: [
    { ...rule, id: 'withdrawn', state: 'retired', stale: true }, { ...rule, title: '字'.repeat(47) + '🧪后续' },
    { ...candidate, id: 'stale', stale: true, title: staleTitle, staleReasons: [staleReason] },
    { ...rule, id: 'review-note', state: 'draft', reviewId: 'D2', at: '2099-01-01' },
    { ...candidate, sourceJob: 'A1', state: 'draft' },
  ], collab: {
    ...live.collab, enabled: true, online: true, memberId: 'self', members, conflicts: [],
    takeovers: [{ id: 'T1', domain: 'circuit', state: 'pending', fromName: '林工', note: takeoverNote }],
    demands: [{ id: 'D1', toDomain: 'circuit', state: 'open', title: '间距回验', comments: [], anchors: [] }, demand],
    history: [{ kind: 'joined', name: '陈工', domains: ['circuit'], at: '2026-01-01' }],
  } };
  const prior = { id: 'D0', projectId: live.project.id, major: 1, state: 'approved', sha: 'previous', rev: 1 };
  const drawing = { id: 'D2', projectId: live.project.id, major: 2, state: 'proposed', sha: 'current', rev: 1,
    baseHash: prior.sha, title: '候选图纸', subject: '电路', sourceJob: 'A1', sourceCurrent: true };
  const detail = { ...drawing, comparison: { baseId: prior.id, baseSha: prior.sha, baseMajor: 1,
    rows: [{ name: '电容', before: '2', after: '3', unit: 'pF' }] } };
  const received = [], materials = [], detailReads = [];
  let releasePlan;
  const pendingPlan = new Promise((resolve) => { releasePlan = resolve; });
  // Delay delivery after the response has arrived, without relying on network timing.
  const holdRead = (read, id) => p.evaluate(([read, id]) => {
    const original = window.fetch;
    delete window.releaseRead;
    window.fetch = async (url, options) => {
      const response = await original(url, options);
      const params = new URL(url, location.href).searchParams;
      if (params.get('read') === read && params.get('id') === id) {
        window.fetch = original;
        await response.clone().arrayBuffer();
        await new Promise((resolve) => { window.releaseRead = resolve; });
      }
      return response;
    };
  }, [read, id]);
  await p.route('**/api/core*', async (route) => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== base) return route.fallback();
    if (req.method() === 'POST' && req.postDataJSON().action === 'planTask') {
      await pendingPlan;
      return route.fulfill({ json: { plan: { flow: 'design', task: '旧项目的方案' } } });
    }
    if (req.method() === 'POST' && req.postDataJSON().action === 'collabLeave') {
      received.push(req.postDataJSON());
      return route.fulfill({ status: 400, json: { error: received.length === 1 ? '当前服务不支持此操作' : longError } });
    }
    const read = url.searchParams.get('read');
    if (read === 'state') {
      const project = url.searchParams.get('project') === second.id ? second : state.project;
      if (url.searchParams.get('after') === state.cursor) return route.fulfill({ status: 204 });
      return route.fulfill({ json: { ...state, project } });
    }
    if (read === 'reviews') return route.fulfill({ json: { items: [drawing, prior, ...materials], sandboxes: [], scratch: {} } });
    if (read === 'review') {
      const id = url.searchParams.get('id'), item = materials.find((d) => d.id === id);
      detailReads.push(id);
      return route.fulfill({ json: item ? { ...item, parameters: { C: item.rev } } : id === prior.id ? prior : detail });
    }
    if (read === 'history' && url.searchParams.get('id') === 'stale') {
      const card = state.cards.find((c) => c.id === 'stale');
      return route.fulfill({ json: { history: [{ ...card, body: cardBody, refs: [], tags: [] }], impact: [], affected: [] } });
    }
    if (read === 'run' && url.searchParams.get('id') === 'bad')
      return route.fulfill({ status: 400, json: { error: longError } });
    return route.fallback();
  });
  await holdRead('review', drawing.id);
  await L('[data-do=refresh]').click();
  await L('#nav [data-key=home]').click();
  await L('#inboxMore').waitFor();
  await L('#changeSpot').scrollIntoViewIfNeeded();
  await p.waitForFunction(() => typeof window.releaseRead === 'function');
  const attrs = (sel, key) => L(sel).evaluateAll((nodes, key) => nodes.map((n) => n.dataset[key]), key);
  assert.deepEqual(await attrs('#inbox .inbox-card:visible', 'kind'), ['choice', 'stale', 'takeover', 'demand']);
  assert.equal(await L('#nav [data-key=home] .sideCount').innerText(), '6');
  assert.match(await L('#inboxMore').innerText(), /还有 2 项/);
  await L('#inboxMore').click();
  assert.deepEqual(await attrs('#inbox .inbox-card:visible', 'kind'), ['choice', 'stale', 'takeover', 'demand', 'review', 'run']);
  assert.deepEqual(await attrs('#inbox .inbox-card', 'source'), ['ai', 'knowledge', 'peer', 'peer', 'drawing', 'ai']);
  assert.equal(await L('#choiceSpot .choice-card').count(), 1);
  const choice = L('#choiceSpot .choice-card'), heading = choice.locator('h3.aw-clamp');
  const stale = L('#inbox [data-kind=stale] .aw-clamp');
  await checkClamp(stale.filter({ hasText: staleTitle }), staleTitle, 2);
  await checkClamp(stale.filter({ hasText: staleReason }), staleReason, 2);
  await stale.filter({ hasText: staleTitle }).click();
  await checkClamp(L('#panel[open] .caption h2'), staleTitle, 2);
  const body = L('#panel[open] .inside > .aw-clamp').filter({ hasText: cardBody });
  const expandBody = await checkClamp(body, cardBody, 6);
  await expandBody.click();
  assert.equal(await expandBody.getAttribute('aria-expanded'), 'true');
  assert.equal(await body.innerText(), cardBody);
  await p.keyboard.press('Escape');
  await L('#panel').waitFor({ state: 'hidden' });
  await L('#inbox [data-kind=run] [data-do=run]').click();
  await L('#alert').filter({ hasText: longError }).waitFor();
  assert.equal(await L('#toast').evaluate((el) => getComputedStyle(el).webkitLineClamp), '2');
  assert((await L('#toast').innerText()).length < longError.length);
  await fit();
  const toggle = await checkClamp(heading, question.question, 2);
  await checkClamp(choice.locator('.choice-why'), question.why, 3);
  const collapsed = (await heading.boundingBox()).height;
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
  assert((await heading.boundingBox()).height > collapsed);
  state.cursor = 'after-expansion';
  state.collab.demands[0].title = '间距回验已更新';
  await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await L('#inbox [data-kind=demand]').filter({ hasText: '间距回验已更新' }).waitFor();
  assert.equal(await toggle.innerText(), '收起', '轮询重绘应保留展开状态');
  assert((await heading.boundingBox()).height > collapsed);
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert.equal((await heading.boundingBox()).height, collapsed);
  assert.equal(await choice.locator('input[type=radio]').count(), 2);
  assert.equal(await choice.locator('.choice-actions [data-do=answerChoice]').count(), 1);
  assert.equal(await L('button .aw-more').count(), 0);
  assert.deepEqual(await attrs('#agentBoard .agent-group', 'run'), ['one', 'two']);
  assert.deepEqual(await attrs('#agentBoard .agent-card', 'step'), ['A1', 'A2', 'A3', 'B1', 'B2']);
  assert.deepEqual(await attrs('#agentBoard .agent-card', 'state'), ['done', 'asking', 'queued', 'running', 'waiting']);
  assert.match(await L('.agent-card[data-step=B1]').innerText(), /sample-model.*正在核对峰值/s);
  await L('#roles .worker.working[data-run=two]').click();
  assert.equal(await L('#agentBoard .focused').getAttribute('data-run'), 'two');
  await L('#roles .worker.asking[data-run=one]').click();
  assert.deepEqual(await attrs('#knowledgeFunnel [data-kp]', 'kp'), ['active', 'potential', 'draft', 'stale']);
  assert.deepEqual(await L('#knowledgeFunnel .kp-count').allInnerTexts(), ['1', '1', '2', '1']);
  assert.equal(await L('#newKnowledge [data-card]').first().getAttribute('data-card'), 'review-note');
  const change = L('#changeSpot [data-do=inspect][data-key=D2][data-index="0"]');
  await L('#changeSpot').scrollIntoViewIfNeeded();
  await p.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.deepEqual(detailReads, ['D2'], '轮询和切换焦点应复用同一对照请求');
  await L('#nav [data-key=runs]').click();
  assert.equal(await L('#changeSpot').count(), 0);
  await p.evaluate(() => window.releaseRead());
  await L('#nav [data-key=home]').click();
  await L('#changeSpot').scrollIntoViewIfNeeded();
  await change.waitFor();
  assert.deepEqual(detailReads, ['D2'], '旧行已卸载时返回的对照仍应写入缓存');
  console.log('PASS 首页对照在途请求复用，切换页面后迟到的对照仍可回读。');
  for (const width of [320, 390, 900, 970, 1024, 1440]) {
    await p.setViewportSize({ width, height: 900 });
    await fit();
    if (width === 900) {
      const lead = await choice.locator('.choice-lead').boundingBox();
      const options = await choice.locator('fieldset').boundingBox();
      assert(lead.y + lead.height <= options.y, '900px 下选择题应上下排列');
    }
    if (process.env.AW_UI_SHOTS && (width === 390 || width === 1440)) {
      await p.evaluate(() => window.scrollTo(0, 0));
      await p.screenshot({ path: path.join(process.env.AW_UI_SHOTS, 'dashboard-' + width + '.png'), fullPage: true });
    }
  }
  console.log('PASS 收件箱六类排序、折叠与来源，多轮岗位实时状态、焦点切换、四层计数与窄屏宽度。');

  stage = '知识与图纸抽屉';
  await p.evaluate(() => {
    window.disposed = [];
    window.CoreKnowledge = { open(host, opts) {
      host.innerHTML = '<div class="ck-root" data-view="evolution" data-lens="draft" data-focus="picked"><button>对照</button></div>';
      host.querySelector('button').onclick = () => opts.onInspect('D2', { index: 0 });
      host.dataset.view = opts.view;
      host.dataset.lens = opts.lens;
      const update = ({ materials }) => { window.knowledgeMaterials = structuredClone(materials); };
      update(opts);
      return { update, focus(id) { host.dataset.restored = id; }, destroy() { disposed.push('left'); } };
    } };
    window.CoreReview = { inspect(host, opts) {
      host.textContent = opts.base.id + ' → ' + opts.current.id + ' / ' + opts.focus.index;
      if (opts.onBack) {
        const back = document.createElement('button');
        back.textContent = '返回知识';
        back.onclick = opts.onBack;
        host.append(back);
      }
      return { destroy() { disposed.push('right'); } };
    } };
  });
  const trigger = L('#knowledgeFunnel [data-kp=stale]');
  const left = L('#knowledgeDrawer'), right = L('#inspector');
  await holdRead('history', 'stale');
  const oldCard = await L('#inbox [data-kind=stale] [data-do=card]').elementHandle();
  await oldCard.click();
  await p.waitForFunction(() => typeof window.releaseRead === 'function');
  await trigger.click();
  await left.locator('.ck-root').waitFor();
  await p.keyboard.press('Escape');
  assert.deepEqual(await p.evaluate(() => window.disposed.splice(0)), ['left']);
  await p.evaluate(() => window.releaseRead());
  await p.waitForFunction((b) => !b.dataset.busy, oldCard);
  assert.equal(await L('#panel[open], .aw-drawer.open').count(), 0, '抽屉开关后，迟到的知识卡不得弹出');
  await trigger.click();
  assert.equal(await left.locator('.drawer-host').getAttribute('data-lens'), 'stale');
  await left.locator('.ck-root button').click();
  await right.getByText('返回知识').waitFor();
  assert.equal(await left.getAttribute('aria-hidden'), 'true');
  assert.equal(await L('.aw-drawer.open').count(), 1);
  assert.match(await right.innerText(), /D0 → D2 \/ 0/);
  await right.getByText('返回知识').click();
  await left.locator('[data-view=evolution][data-lens=draft][data-restored=picked]').waitFor();
  assert.equal(await right.getAttribute('aria-hidden'), 'true');
  stage = '知识抽屉增量更新';
  await p.waitForFunction(() => window.knowledgeMaterials.some((m) => m.id === 'D2'));
  await p.evaluate(() => {
    const original = window.fetch;
    let active = 0, peak = 0;
    window.fetch = async (url, options) => {
      const params = new URL(url, location.href).searchParams;
      if (params.get('read') !== 'review') return original(url, options);
      peak = Math.max(peak, ++active);
      try { return await original(url, options); }
      finally { active--; }
    };
    window.finishTracking = () => { window.fetch = original; return peak; };
  });
  const firstRead = detailReads.length;
  for (let i = 0; i < 7; i++) materials.push({
    ...prior, id: 'M' + i, sha: 'm' + i, sourceJob: 'A1', isCurrent: true, sourceCurrent: true,
  });
  state.cursor = 'new-drawings';
  await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await p.waitForFunction(() => window.knowledgeMaterials.filter((m) => m.parameters?.C === 1).length === 7);
  const peak = await p.evaluate(() => window.finishTracking());
  assert(peak > 0 && peak <= 4, '图纸详情并发超过上限 ' + peak);
  assert.deepEqual(detailReads.slice(firstRead).sort(), materials.map((m) => m.id));
  await left.locator('.ck-root').evaluate((root) => { root.dataset.focus = 'M3'; });
  Object.assign(materials[0], { rev: 2, sha: 'm0-r2' });
  materials[1].sourceCurrent = false;
  materials[2].isCurrent = false;
  materials[3].isCurrent = false;
  state.cursor = 'revised-drawing';
  await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await p.waitForFunction(() => window.knowledgeMaterials.some((m) => m.id === 'M0' && m.parameters?.C === 2));
  const latest = await p.evaluate(() => window.knowledgeMaterials);
  assert.equal(latest.filter((m) => m.id === 'M0').length, 1, '旧版图纸须移除');
  assert.equal(latest.find((m) => m.id === 'M1').sourceCurrent, false);
  assert(!latest.some((m) => m.id === 'M2'), '已失效的非固定基线不得保留');
  assert.equal(latest.find((m) => m.id === 'M3').isCurrent, false, '已固定的旧基线须同步最新状态');
  assert.deepEqual(detailReads.slice(firstRead + 7), ['M0'], '只补拉换版的图纸');
  console.log('PASS 图纸新增 7 份，详情峰值并发 ' + peak + '，只补拉 1 份换版详情并同步基线和来源状态。');
  stage = '知识与图纸抽屉';
  materials.length = 0;
  state.cards = state.cards.filter((c) => c.id !== 'stale');
  state.cursor = 'after-verification';
  await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  await trigger.locator('.kp-count').filter({ hasText: '0' }).waitFor();
  await p.keyboard.press('Escape');
  assert.equal(await L('.aw-drawer.open').count(), 0);
  assert.equal(await L('#inbox .inbox-card[data-kind=stale]').count(), 0);
  assert(await trigger.evaluate((el) => document.activeElement === el));
  await change.click();
  await right.filter({ hasText: 'D0 → D2 / 0' }).waitFor();
  assert.equal(await right.getByText('返回知识').count(), 0);
  await L('#drawerBackdrop').click({ position: { x: 5, y: 5 } });
  assert.deepEqual(await p.evaluate(() => window.disposed), ['left', 'right', 'left', 'right']);
  // Hold just the base response. A late completion cannot attach its inspector to another project.
  await holdRead('review', prior.id);
  await change.click();
  await p.waitForFunction(() => typeof window.releaseRead === 'function');
  await L('#project').selectOption(second.id);
  await L('#breadcrumb').filter({ hasText: second.name }).waitFor();
  await p.evaluate(() => window.releaseRead());
  await L('#inspector[aria-hidden=true]').waitFor({ state: 'attached' });
  await trigger.click();
  await left.locator('.ck-root').waitFor();
  await L('#project').selectOption(live.project.id);
  await L('#breadcrumb').filter({ hasText: live.project.name }).waitFor();
  assert.deepEqual(await p.evaluate(() => window.disposed), ['left', 'right', 'left', 'right', 'left']);
  assert.equal(await L('.aw-drawer.open, #inspector .drawer-host > *').count(), 0);
  await p.evaluate(() => { window.CoreKnowledge = window.CoreReview = undefined; });
  await trigger.click();
  await left.getByText(/知识视图暂未加载/).waitFor();
  await left.locator('[data-do=closeDrawer]').click();
  await L('#changeSpot').scrollIntoViewIfNeeded();
  await change.click();
  await right.getByText(/图纸对照暂未加载/).waitFor();
  await p.keyboard.press('Escape');
  assert.equal(await L('.aw-drawer.open').count(), 0);
  console.log('PASS 知识与对照互斥，加载前版、轮询后恢复视角与焦点，切换项目销毁实例并忽略迟到回执，缺模块时提示。');

  await L('#teamBadge').click();
  await L('.team-history [data-event=joined]').waitFor();
  await checkClamp(L('[data-takeover=T1] .aw-clamp').filter({ hasText: takeoverNote }), takeoverNote, 3);
  await checkTeamPrefill(p, demand, fit);
  stage = '切换项目后丢弃迟到方案';
  await L('#roughIdea').fill('本项目想法');
  await L('#planTweak').fill('本项目补充');
  const oldPlan = await L('#draftPlanBtn').elementHandle();
  await oldPlan.click();
  assert(await oldPlan.isDisabled());
  p.once('dialog', (d) => d.accept());
  await L('#project').selectOption(second.id);
  await L('#breadcrumb').filter({ hasText: second.name }).waitFor();
  await L('#nav [data-key=flow]').click();
  releasePlan();
  await p.waitForFunction((b) => !b.dataset.busy, oldPlan);
  for (const sel of ['#roughIdea', '#planTweak', '#flowForm [name=task]']) assert.equal(await L(sel).inputValue(), '');
  assert.equal(await L('#planSummary').textContent(), '');
  await L('#project').selectOption(live.project.id);
  await L('#breadcrumb').filter({ hasText: live.project.name }).waitFor();
  console.log('PASS 切换项目清空想法和修补意见，旧请求迟到时不回填。');
  stage = '退出团队兼容';
  await L('#teamBadge').click();
  await L('[data-do=teamLeave]').click();
  assert.deepEqual(await L('#panelForm [name=to] option').evaluateAll((opts) => opts.map((o) => o.value)), ['', 'other']);
  await L('#confirmAction').click();
  await L('#panelError').filter({ hasText: '当前服务不支持此操作' }).waitFor();
  assert(!Object.hasOwn(received[0], 'to'));
  await L('#panelForm [name=to]').selectOption('other');
  await L('#confirmAction').click();
  await p.waitForFunction(() => !document.querySelector('#confirmAction').disabled);
  assert.equal(received[1].to, 'other');
  await L('#panelError').filter({ hasText: longError }).waitFor();
  assert(await L('#panelError').evaluate((el) => el.clientHeight <= 120 && el.scrollHeight > el.clientHeight));
  await fit();
  console.log('PASS 成员退出只列在线接手人，默认省略 to，旧服务的错误正常显示。');
}

async function run(browser) {
  const ctx = await browser.newContext({
    acceptDownloads: true,
    viewport: { width: 1480, height: 960 },
    locale: 'zh-CN',
  });
  ctx.setDefaultTimeout(8300);
  ctx.on('page', (p) => p.on('pageerror', (e) => errors.push(clean(e.message))));
  await ctx.route('**/*', (route) => {
    const request = route.request(),
      url = new URL(request.url());
    if (url.protocol === 'blob:') return route.continue();
    if (
      url.origin !== base ||
      request.url().includes(config.ticket) ||
      url.searchParams.get('id') === 'TEST' ||
      (url.pathname.startsWith('/api/') && !['/api/core', '/api/session'].includes(url.pathname))
    ) {
      errors.push('意外的非隔离请求');
      return route.abort();
    }
    if (url.pathname === '/api/core' && request.method() === 'POST') {
      const action = request.postDataJSON().action;
      if (!['project', 'capture', 'suggest', 'revise', 'preview', 'dispatch', 'activate'].includes(action)) {
        errors.push('出现未授权操作');
        return route.abort();
      }
      actions.push(action);
    }
    return route.continue();
  });
  const p = await ctx.newPage();
  const L = (sel) => p.locator(sel);
  const nav = (key) => L('#nav [data-do=nav][data-key="' + key + '"]').click();
  const dialog = L('#panel[open]');
  const field = (name) => L('#panelForm [name="' + name + '"]');
  const card = (id) => L('article[data-card="' + id + '"]');
  const close = async () => {
    await dialog.locator('[data-do=close]').first().click();
    await dialog.waitFor({ state: 'hidden' });
  };
  const mutation = async (action, fn) => {
    const [res] = await Promise.all([
      p.waitForResponse(
        (r) =>
          new URL(r.url()).pathname === '/api/core' &&
          r.request().method() === 'POST' &&
          r.request().postDataJSON().action === action,
      ),
      fn(),
    ]);
    const body = await res.json();
    if (!res.ok()) throw Error(action + ' HTTP ' + res.status() + ' ' + clean(body.error));
    return body;
  };
  const submit = (action) => mutation(action, () => L('#confirmAction').click());
  const state = async (pid) =>
    p.evaluate(async (id) => {
      const res = await fetch('/api/core?read=state&project=' + encodeURIComponent(id), {
        cache: 'no-store',
      });
      if (!res.ok) throw Error('临时状态读取失败');
      return res.json();
    }, pid);
  const fit = async () => {
    const overflow = await p.evaluate(() =>
      [
        document.documentElement,
        ...document.querySelectorAll('#shell,#content,#panel[open],#panel[open] .inside'),
      ]
        .filter((e) => e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)
        .map((e) => [e.id || e.tagName, e.clientWidth, e.scrollWidth]),
    );
    assert.deepEqual(overflow, [], '桌面内容越界 ' + JSON.stringify(overflow));
  };
  await p.goto(base + '/entry#' + config.ticket);
  await L('#firstProject').waitFor();
  assert.equal(await L('#firstProject button').count(), 1);
  assert(!new URL(p.url()).hash);
  assert.equal(await L('[data-do=trial]').count(), 0);
  stage = '建立项目';
  assert(await L('#firstProject [name=projectType][value=personal]').isChecked());
  const protectedDraft = () => p.evaluate(() => !window.dispatchEvent(new Event('beforeunload', { cancelable: true })));
  assert.equal(await protectedDraft(), false);
  for (const field of ['name', 'goal']) {
    const input = L('#firstProject [name=' + field + ']');
    await input.fill('尚未提交');
    assert.equal(await protectedDraft(), true, field + ' 单独填写时须保护立项草稿');
    await input.fill('');
    assert.equal(await protectedDraft(), false);
  }
  await checkTitle(L('#firstProject [name=name]'), 80);
  await p.fill('#firstProject [name=name]', config.project);
  await checkTitle(L('#firstProject [name=name]'), 80);
  await p.fill('#firstProject [name=goal]', '同版核对接口和适用范围，限离线资料。');
  const project = await mutation('project', () => L('#firstProject button[type=submit]').click());
  await L('#captureText').waitFor();
  assert.equal(await L('#project').inputValue(), project.id);
  await checkTheme(p);
  stage = '记录人工意见';
  await p.fill('#captureText', config.rule);
  const saved = await mutation('capture', () => L('#saveNote').click());
  await p.waitForFunction(() => document.querySelector('#captureText')?.value === '');
  const draft = (await state(project.id)).cards.find((c) => c.id === saved.id);
  assert(draft && draft.origin === 'human' && draft.state === 'draft' && draft.rev === 1);
  await nav('memory');
  const source = card(saved.id);
  await source.locator('[data-do=edit]').click();
  assert.equal(await field('kind').locator('option[value=target]').textContent(), '设计指标');
  await field('kind').selectOption('rule');
  assert.equal(await field('body').inputValue(), config.rule);
  await checkTitle(field('title'), 160);
  await field('title').fill('合成接口规则');
  await checkTitle(field('title'), 160);
  await field('scope').fill('本轮接口清单');
  await field('source').fill('隔离用例 R-A');
  await field('reason').fill('仅确认合成样本规则');
  assert(!(await field('active').isChecked()));
  await field('active').check();
  await submit('revise');
  await dialog.waitFor({ state: 'hidden' });
  await source.filter({ hasText: '常驻' }).waitFor();
  const rule = (await state(project.id)).cards.find((c) => c.id === saved.id);
  assert.equal(rule.rev, 2);
  assert.equal(rule.kind, 'rule');
  assert.equal(rule.state, 'active');
  assert(!rule.stale);
  await fit();
  console.log('PASS 新建项目 → 首页记录人工待核 R1 → 知识库明确核实为现行工作规范 R2。');

  stage = '图纸与推演标题字数';
  await nav('review');
  for (const action of ['newReview', 'newSandbox']) {
    await L('[data-do=' + action + ']').click();
    await checkTitle(field('title'), 160);
    await close();
  }

  stage = '默认五岗预览与取消';
  await nav('flow');
  const form = L('#flowForm');
  await form.waitFor();
  assert(await form.locator('[name=flow][value=design]').isChecked());
  await form.locator('[name=task]').fill('核对接口的工作边界');
  await form.locator('[name=accept]').fill('列出依据、工况与反例。');
  async function preview() {
    const result = await mutation('preview', () => L('#preview').click());
    await dialog.waitFor();
    assert.equal(result.count, 5);
    assert.equal(result.maximum, 9);
    assert.deepEqual(
      result.steps.map((s) => s.worker),
      config.order,
    );
    assert.deepEqual(result.blockers, []);
    for (const step of result.steps) {
      assert.equal(step.selected.length, 1);
      assert.equal(step.selected[0].id, saved.id);
      assert.equal(step.selected[0].rev, 2);
      assert(step.text.includes(config.rule));
    }
    assert.equal(await dialog.locator('.task-block').count(), 5);
    assert(!(await field('allow').isChecked()));
    assert(await L('#confirmAction').isDisabled());
    assert(!actions.includes('dispatch'));
    await fit();
    return result;
  }
  const first = await preview();
  await close();
  assert.equal((await state(project.id)).runs.length, 0);
  const again = await preview();
  assert.equal(again.digest, first.digest);
  stage = '五岗确认派发';
  await field('allow').check();
  const job = await submit('dispatch');
  assert.equal(job.ids.length, 5);
  assert.equal(actions.filter((v) => v === 'dispatch').length, 1);
  const run = L('#panelForm[data-runid="' + job.id + '"]');
  await run.waitFor();
  await run
    .getByText(/5\/5 步已交付/)
    .first()
    .waitFor({ timeout: 16000 });
  assert.equal(await run.locator('.task-block').count(), 5);
  const fresh = await state(project.id);
  const candidate = fresh.cards.find((c) => c.origin === 'worker');
  assert(candidate && candidate.state === 'draft' && !candidate.stale);
  assert.equal(candidate.sourceJob, job.ids.at(-1));
  assert.deepEqual(candidate.refs, [{ id: saved.id, rev: 2 }]);
  assert.equal(fresh.runs.length, 1);
  assert.equal(fresh.runs[0].state, 'done');
  assert(fresh.runs[0].steps.every((s) => s.attempts === 1 && s.resultVersion === 1));
  console.log(
    'PASS 首次预览取消未派工，确认后按默认五个岗位执行，各岗引用同一条 R2，知识岗只生成一份待核记录。',
  );

  stage = '回看与下载单文件网页';
  await close();
  await nav('memory');
  await card(candidate.id).filter({ hasText: '待核' }).waitFor();
  await nav('runs');
  await L('#content [data-do=run][data-key="' + job.id + '"]')
    .first()
    .click();
  await run.waitFor();
  const view = run.locator('.task-block').last();
  assert((await view.textContent()).includes(config.output));
  const [download] = await Promise.all([
    p.waitForEvent('download'),
    view.locator('[data-do=jobPage]').click(),
  ]);
  assert(download.suggestedFilename().endsWith('.html'));
  const documentText = fs.readFileSync(await download.path(), 'utf8');
  assert(documentText.includes('aw-material') && documentText.includes('nonce-'));
  assert(!documentText.includes(config.ticket));
  const archive = await browser.newContext({ offline: true, viewport: { width: 1280, height: 820 } });
  await archive.route('**/*', (route) => {
    errors.push('离线网页请求外部资源');
    return route.abort();
  });
  const offline = await archive.newPage();
  offline.on('pageerror', (err) => errors.push(clean(err.message)));
  await offline.setContent(documentText);
  await offline.locator('.cr-root').waitFor({ timeout: 4000 });
  assert((await offline.locator('.cr-summary').textContent()).includes(config.output));
  assert.equal(await offline.locator('[data-review=approve], [data-review=return]').count(), 0);
  const record = await offline.evaluate(() => JSON.parse(document.querySelector('#aw-material').textContent));
  assert.equal(record.sourceJob, job.ids.at(-1));
  assert.equal(record.sourceRev, 1);
  assert.equal(record.sourceHash, createHash('sha256').update(record.summary, 'utf8').digest('hex'));
  for (const field of [
    'context',
    'coreContext',
    'sourceKey',
    'history',
    'prompt',
    'token',
    'proof',
    'mission',
    'runkey',
  ]) {
    assert(!Object.hasOwn(record, field), '离线材料不应附加私有字段 ' + field);
  }
  assert(!JSON.stringify(record).includes(config.rule), '不应将原始工作包嵌入离线材料');
  assert(!JSON.stringify(record).includes(config.ticket));
  assert.equal(record.engineeringApproved, false);
  assert.equal(record.materialOnly, true);
  assert.equal(record.state, 'delivery');
  await archive.close();
  await close();
  console.log('PASS 从工作记录回看知识岗交付，下载离线网页并断网重开，交付来源和版次相符，无审批入口。');

  stage = '上游规则修订与关联失效';
  await nav('memory');
  await source.getByRole('button', { name: '查看依据与影响', exact: true }).click();
  await dialog.locator('[data-do=edit]').click();
  await field('body').fill(config.updated);
  await field('source').fill('隔离用例 R-B');
  await field('reason').fill('增加最坏负载核对条件');
  await field('active').check();
  await submit('revise');
  await dialog.waitFor({ state: 'hidden' });
  const changed = await state(project.id);
  assert.equal(changed.cards.find((c) => c.id === saved.id).rev, 3);
  assert.equal(changed.cards.find((c) => c.id === saved.id).state, 'active');
  assert.deepEqual(changed.cards.find((c) => c.id === candidate.id).refs, [{ id: saved.id, rev: 2 }]);
  assert(changed.cards.find((c) => c.id === candidate.id).stale);
  assert(changed.runs[0].stale);
  await card(candidate.id).filter({ hasText: '需复查' }).waitFor();
  await source.getByRole('button', { name: '查看依据与影响', exact: true }).click();
  const affected = dialog.locator('.lineage').filter({ hasText: '需复查' });
  await affected.first().waitFor();
  await close();
  await nav('runs');
  await L('#content [data-do=run][data-key="' + job.id + '"]')
    .first()
    .click();
  await run.filter({ hasText: '需复查' }).waitFor();
  await p.setViewportSize({ width: 1280, height: 800 });
  assert.equal(await run.locator('[data-do=collect],[data-do=operate][data-key$="|approve"]').count(), 0);
  assert.equal(actions.filter((v) => v === 'dispatch').length, 1);
  await fit();
  assert.deepEqual(errors, []);
  console.log('PASS R3 规则生效，原工作与知识稿均显示需复查，旧稿不能接收或再次收录。');
  stage = '重验修订与工程记号导出';
  await close();
  await nav('memory');
  const stale = card(candidate.id);
  await stale.getByRole('button', { name: '重验修订' }).click();
  await dialog.getByText(/经人工复核的新修订/).waitFor();
  assert.equal(await field('ref').isChecked(), false);
  assert.equal(await field('active').isChecked(), false);
  await field('reason').fill('重验 R3');
  await field('source').fill('　 ');
  await L('#confirmAction').click();
  await L('#panelError').filter({ hasText: '重验修订须勾选现行依据卡，或写明核实后的外部依据与定位。' }).waitFor();
  p.once('dialog', (d) => d.accept());
  await close();
  await stale.getByRole('button', { name: '查看依据与影响' }).click();
  await dialog.getByRole('button', { name: '重验修订' }).click();
  await field('ref').check();
  await field('source').fill('');
  await field('reason').fill('检查 /M1/M2 和 /top/bgr_core，比例 A:/B');
  await field('active').check();
  const updated = await submit('revise');
  await dialog.waitFor({ state: 'hidden' });
  assert.equal(updated.id, candidate.id);
  assert.equal(updated.rev, 2);
  await stale.filter({ hasText: '现行' }).waitFor();
  assert.equal(await stale.getByRole('button', { name: '重验修订' }).count(), 0);
  const revised = (await state(project.id)).cards.find((c) => c.id === candidate.id);
  assert.deepEqual(revised.refs, [{ id: saved.id, rev: 3 }]);
  assert.equal(revised.stale, false);
  assert.equal(revised.sourceJob, candidate.sourceJob);
  p.once('dialog', (d) => d.accept());
  const [bundle] = await Promise.all([p.waitForEvent('download'), L('#export').click()]);
  assert.equal(await bundle.failure(), null);
  assert(bundle.suggestedFilename().endsWith('.zip'));
  assert.deepEqual(errors, []);
  console.log('PASS 人工重验同号升级 R2，旧工作继续失效，层级与比例记号可导出。');
  const live = await state(project.id);
  await checkPlanAndSandbox(ctx, live, first);
  await checkKnowledgeTiers(ctx, live);
  await checkDashboard(p, live, fit);
  await checkDocIngestAndArchive(ctx, live);
  stage = '跨标签显式锁定';
  // A 204 keeps the old document in place so its contents can be checked after the redirect.
  await p.route(base + '/entry', (route) => route.fulfill({ status: 204 }));
  const sibling = await ctx.newPage();
  await sibling.goto(base + '/entry');
  assert(await p.evaluate(() => window.__awHasDraft()));
  await sibling.evaluate(() => localStorage.removeItem('aw-desk.access.v1'));
  await L('body[hidden]').waitFor({ state: 'attached' });
  assert.equal(await L('#panel[open], #panelBody > *, #content > *, #reviewPage > *').count(), 0);
  console.log('PASS 另一标签显式锁定时，即使跳转未完成也已遮蔽工作台并清空未提交弹窗。');
  assert.deepEqual(errors, []);
  await ctx.close();
}

// All writes, including project deletion, stay inside this tab's in-memory fixture.
async function checkDocIngestAndArchive(ctx, live) {
  stage = '文档建项与自动收录待核卡';
  const p = await ctx.newPage(), L = (sel) => p.locator(sel);
  const nav = (key) => L('#nav [data-key=' + key + ']').click();
  const panel = L('#panel[open]'), submit = L('#confirmAction');
  const projectId = 'P-doc', archiveId = 'A-doc', projectName = '电源启动验证';
  const previewDigest = 'd'.repeat(64);
  const goal = '启动过冲不高于 1.3 V', revised = goal + '，交付温度扫描';
  const task = '比较启动峰值', accept = '附上全温波形', tags = ['上电', '过冲'];
  const checkNotes = ['缺少最低工作温度', 'TBD 负载需人工核对'];
  const categories = { rules: '设计规范与边界约束', targets: '设计指标与交付规格', decisions: '架构与关键技术决定',
    lessons: '经验归纳与反例教训', evidence: '实测与仿真验证证据', pending: '未决问题与待核备查' };
  const tiers = { verified: '已核实现行', needs_recheck: '上游换版需重验',
    unverified_draft: '未核草稿·仅备查', retired_trace: '已撤回留痕' };
  const storageLabel = '本机 core/knowledge_archive 独立存档库';
  const drafts = (fileName) => ['启动峰值', '交付波形'].map((item, i) => ({
    title: fileName + ' · ' + item, kind: i ? 'rule' : 'target', body: i ? accept : goal, scope: '启动',
    source: fileName + ' [P1]', tags, state: 'draft', needsCheck: true, checkReason: checkNotes[i],
  }));
  const writes = [], cards = [], blocker = '仍有运行中的 AI 任务';
  let releaseUpload, releaseProject, notifyProject;
  const uploadPending = new Promise((resolve) => { releaseUpload = resolve; });
  const projectPending = new Promise((resolve) => { releaseProject = resolve; });
  const projectVisible = new Promise((resolve) => { notifyProject = resolve; });
  let project = null, archive, rows, blockers = [blocker];
  await p.route('**/api/core*', async (route) => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== base || url.pathname !== '/api/core') return route.fallback();
    const reply = (json) => route.fulfill({ json });
    switch (url.searchParams.get('read')) {
      case 'state':
        return route.fulfill({ headers: { 'X-AW-Token': 'isolated' }, json: {
          ...live, project, projects: project ? [project] : [], projectHistory: [], runs: [], cards: project ? cards : [],
          archiveStats: { storageLabel, archiveCount: archive ? 1 : 0, archivedCardCount: archive?.cardCount || 0,
            verifiedCardCount: archive ? 1 : 0 },
        } });
      case 'reviews': return reply({ items: [], sandboxes: [], scratch: {} });
      case 'archives': {
        const { cards, ...summary } = archive || {};
        return reply({ archives: archive ? [summary] : [] });
      }
      case 'archive': return reply(url.searchParams.get('id') === archiveId ? archive : null);
      case 'archiveExport':
        return route.fulfill({ contentType: 'application/zip', body: Buffer.from('PK\x05\x06' + '\0'.repeat(18)),
          headers: { 'Content-Disposition': "attachment; filename*=UTF-8''20261228_%E7%94%B5%E6%BA%90_1234abcd.zip" } });
    }
    if (req.method() !== 'POST') return route.fallback();
    const data = req.postDataJSON();
    writes.push(data);
    switch (data.action) {
      case 'ingestDocument':
        await uploadPending;
        return reply({ ok: true, fileName: data.fileName, source: data.mode === 'task_spec' ? 'ai' : 'template', suggestedProjectName: projectName,
          goalDraft: data.existingGoal ? revised : goal, taskDraft: task, acceptDraft: accept, suggestedTags: tags,
          suggestedFlow: 'technical', metrics: [{ name: '峰值' }], deliverables: [{ item: accept }], constraints: [],
          checkNotes, candidateCards: drafts(data.fileName) });
      case 'project':
        project = { ...live.project, id: projectId, name: data.name, goal: data.goal, rev: 1 };
        notifyProject();
        await projectPending;
        return reply({ id: projectId });
      case 'goal':
        project.goal = data.goal;
        return reply({ rev: ++project.rev });
      case 'batchCaptureDrafts':
        return reply({ ok: true, created: data.cards.map((c) => {
          const code = 'K00' + (cards.length + 1), row = { id: code, code, rev: 1, title: c.title };
          cards.push({ ...row, ...c, excerpt: c.body, origin: 'human', library: 'project', refs: [] });
          return row;
        }) });
      case 'previewProjectArchive': {
        rows = cards.map((c, i) => ({ ...c, category: ['pending', 'decisions', 'lessons', 'evidence', 'pending'][i],
          tier: 'unverified_draft', verifyNote: checkNotes[0], canPromotePersonal: false }));
        rows.push({ ...cards[0], id: 'K006', code: 'K006', title: '现行启动规范', state: 'active',
          category: 'rules', tier: 'verified', verifyNote: '已核对常温', canPromotePersonal: true });
        return reply({ ok: true, projectId, projectName, goal: project.goal, goalRev: project.rev, blockers, tiers,
          previewDigest: blockers.length ? 'b'.repeat(64) : previewDigest,
          categories: Object.entries(categories).map(([id, label]) => ({ id, label, count: rows.filter((c) => c.category === id).length })),
          storageLabel, summaryDraft: '保留全温验证缺口', verifyNotes: checkNotes, cards: rows, runCount: 0, drawingCount: 0 });
      }
      case 'archiveAndDeleteProject':
        archive = { archiveId, projectName, goal: project.goal, goalRev: project.rev, summary: data.summary, folderName: 'archive-doc',
          archivedAt: '2026-12-28T10:00:00Z', diskVerified: true, cardCount: rows.length, verifiedCount: 1, verifyNotes: checkNotes,
          cards: rows.map((c) => ({ ...c, cardId: c.id, category: data.categoryOverrides?.[c.id] || c.category })) };
        project = null;
        return reply({ ok: true, archiveId, projectName, folderName: archive.folderName, archivedCount: rows.length,
          promotedCount: 1, nextProjectId: '' });
      case 'restoreArchivedCard':
        if (writes.filter((d) => d.action === data.action).length === 1) return route.abort('connectionreset');
        return reply({ ok: true, code: 'M002', id: 'M002', rev: 1, library: data.library });
      default: errors.push('意外的文档与归档测试写入 ' + data.action); return route.abort();
    }
  });
  const upload = async (selector, name, mode, report) => {
    const buffer = Buffer.from('离线样本文档 ' + name);
    await L(selector).setInputFiles({ name, buffer, mimeType: name.endsWith('.pdf') ? 'application/pdf' : 'application/octet-stream' });
    for (const note of checkNotes) await L(report).filter({ hasText: note }).waitFor();
    const data = writes.at(-1);
    assert.equal(data.action, 'ingestDocument');
    assert.equal(data.mode, mode);
    assert.equal(data.fileName, name);
    assert.equal(data.contentBase64, buffer.toString('base64'));
    assert.equal(data.projectId, project?.id || '');
    assert((await L(report).innerText()).includes(mode === 'task_spec' ? 'AI 保守整理' : '本机保守核对规则'));
    return data;
  };
  const batch = async (count, expected) => {
    await L('#nav [data-key=memory] .sideCount').filter({ hasText: String(count) }).waitFor();
    const data = writes.at(-1);
    assert.equal(data.action, 'batchCaptureDrafts');
    assert.equal(data.projectId, projectId);
    assert(data.requestId);
    assert.deepEqual(data.cards, expected);
  };
  const fit = async () => {
    for (const [colorScheme, width] of [['dark', 320], ['light', 1440]]) {
      await p.emulateMedia({ colorScheme });
      await p.setViewportSize({ width, height: 900 });
      const overflow = await p.evaluate(() => [...document.querySelectorAll(
        'html,#content,#panel[open] .inside,.doc-ingest-preview,.archive-layout,#archiveCatFilters',
      )].filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 1).map((el) => el.id || el.className));
      assert.deepEqual(overflow, [], stage + ' ' + width + 'px ' + JSON.stringify(overflow));
    }
  };
  await p.goto(base + '/');
  await L('#firstProject').waitFor();
  assert.equal(await L('#firstProject button').count(), 1);
  const uploadProject = (file) => upload('#firstProject [data-doc-upload=project]', file, 'project_spec', '#firstProject .doc-ingest-preview');
  const refreshFirst = async () => {
    await L('[data-do=refresh]').click();
    await L('[data-do=refresh]:not([data-busy])').waitFor();
    assert(await L('#firstProject').isVisible(), '自动选中项目不能冲掉首屏表单');
  };
  const firstUpload = uploadProject('指标.docx');
  await L('#firstProject[data-ingesting]').waitFor();
  assert(await p.evaluate(() => window.__awHasDraft()), '在途上传应保护空表单');
  await nav('archive');
  await L('#toast').filter({ hasText: '正在解析文档' }).waitFor();
  project = live.project;
  await refreshFirst();
  project = null;
  releaseUpload();
  await firstUpload;
  assert.equal(await L('#firstProject button').count(), 1);
  assert.equal(await L('#firstProject [name=name]').inputValue(), projectName);
  await checkTitle(L('#firstProject [name=name]'), 80);
  assert.equal(await L('#firstProject [name=goal]').inputValue(), goal);
  assert(await p.evaluate(() => window.__awHasDraft()));
  assert.equal(await L('#firstProject [name=ingestCard]:checked').count(), 2);
  await L('#firstProject [name=ingestCard]').last().uncheck();
  await L('#firstProject [data-doc-upload=project]').setInputFiles({
    name: '超限.docx', buffer: Buffer.alloc(8 * 1024 * 1024 + 1), mimeType: 'application/octet-stream',
  });
  await L('#firstProject .doc-ingest-preview').filter({ hasText: '文档超过 8 MiB 上限' }).waitFor();
  assert.equal(writes.length, 1, '超限文档应在本机拦截，保留上次预览和已勾选项');
  assert.equal(await L('#firstProject [name=ingestCard]:checked').count(), 1);
  assert.equal(await L('#firstProject button').count(), 1);
  await fit();
  const firstGoal = L('#firstProject [name=goal]'), full = '边界'.repeat(6000);
  await firstGoal.fill(full);
  p.once('dialog', (d) => d.dismiss());
  await uploadProject('保留.docx');
  assert.equal(await firstGoal.inputValue(), full);
  assert.equal(await L('#firstProject [name=ingestCard]:checked').count(), 2);
  const manual = '保留手写边界';
  await firstGoal.fill(manual);
  project = live.project;
  await refreshFirst();
  project = null;
  await uploadProject('指标.docx');
  assert.equal(await firstGoal.inputValue(), manual + '\n\n' + goal);
  await L('#firstProject [name=ingestCard]').last().uncheck();
  await L('#firstProject button').click();
  await projectVisible;
  await refreshFirst();
  assert(await L('#firstProject[data-busy]').isVisible());
  releaseProject();
  await batch(1, [drafts('指标.docx')[0]]);
  assert.equal(writes.at(-2).action, 'project');
  assert.equal(project.name, projectName);
  assert.equal(project.goal, manual + '\n\n' + goal);

  stage = '修订目标与知识库文档导入';
  await L('#goalChip').click();
  const update = await upload('#panelForm [data-doc-upload=goal]', '修订.docx', 'project_spec', '#panelForm .doc-ingest-preview');
  assert.equal(update.existingGoal, project.goal);
  assert.equal(await panel.locator('[name=goal]').inputValue(), revised);
  assert.equal(await panel.locator('[name=reason]').inputValue(), '导入文档《修订.docx》核对更新目标');
  await panel.locator('[name=ingestCard]').first().uncheck();
  await submit.click();
  await batch(2, [drafts('修订.docx')[1]]);
  assert.equal(writes.at(-2).action, 'goal');
  assert.equal(project.goal, revised);
  await nav('memory');
  await L('[data-do=importDocCards]').click();
  await upload('#panelForm input[type=file]', '交付.csv', 'cards_only', '#panelForm .doc-ingest-preview');
  await panel.locator('[name=ingestCard]').last().uncheck();
  await submit.click();
  await batch(3, [drafts('交付.csv')[0]]);

  stage = 'PDF 任务整理与保留人工修补';
  await nav('flow');
  const field = (name) => L('#flowForm [name=' + name + ']');
  await upload('#planComposer #planDocInput', '需求.pdf', 'task_spec', '#planSummary');
  assert((await L('#roughIdea').inputValue()).trim());
  assert.equal(await field('task').inputValue(), task);
  assert.equal(await field('accept').inputValue(), accept);
  assert.deepEqual((await field('tags').inputValue()).split(/[,，]\s*/), tags);
  assert(await L('#flowForm [name=flow][value=technical]').isChecked());
  assert((await field('task').locator('..').locator('.aw-count').innerText()).includes('当前 ' + task.length + ' /'));
  await field('task').fill(task + '，另查低温');
  await field('accept').fill(accept + '，含负载条件');
  p.once('dialog', (d) => d.dismiss());
  await upload('#planComposer #planDocInput', '补充需求.pdf', 'task_spec', '#planSummary');
  await L('#flowNotes summary').click();
  await field('notes').first().check();
  await L('#planSummary [data-do=importPlanDocCards]').click();
  await batch(5, drafts('补充需求.pdf'));
  assert.equal(await field('notes').count(), 5);
  assert.deepEqual(await L('#flowNotes [name=notes]:checked').evaluateAll((els) => els.map((el) => el.value)), ['K001']);
  assert.equal(await field('task').inputValue(), task + '，另查低温');
  assert.equal(await field('accept').inputValue(), accept + '，含负载条件');
  assert.equal(writes.some((w) => ['preview', 'dispatch'].includes(w.action)), false);
  console.log('PASS Word 建项、合并目标、知识库勾选导入与 PDF 任务整理均保留待核状态，手动修补保留，无自动派工。');

  stage = '结项阻塞与归档确认';
  await nav('memory');
  await L('[data-do=archiveProject]').click();
  await panel.filter({ hasText: blocker }).waitFor();
  assert.equal(await submit.count(), 0);
  await p.keyboard.press('Escape');
  blockers = [];
  await L('[data-do=archiveProject]').click();
  await submit.waitFor();
  assert.equal(writes.at(-1).projectId, projectId);
  assert.equal(await panel.locator('[data-archive-cat=K001] option').count(), 6);
  assert.equal(await panel.locator('[name=promotePersonal]').count(), 1);
  assert.equal(await panel.locator('[name=summary]').inputValue(), '保留全温验证缺口');
  assert(await panel.locator('[name=confirmName]').evaluate((field) => field.required && !field.value));
  await fit();
  await panel.locator('[data-archive-cat=K001]').selectOption('targets');
  await panel.locator('[name=promotePersonal][value=K006]').check();
  await panel.locator('[name=confirmName]').fill(projectName + '（误填）');
  await submit.click();
  await L('#panelError').filter({ hasText: '项目名称不一致' }).waitFor();
  assert.equal(writes.at(-1).action, 'previewProjectArchive', '项目名不符时不能发出删除请求');
  await panel.locator('[name=confirmName]').fill(projectName);
  await submit.click();
  await L('#nav [data-key=archive][aria-current=page]').waitFor();
  const deletion = writes.at(-1);
  assert.equal(deletion.action, 'archiveAndDeleteProject');
  assert.equal(deletion.projectId, projectId);
  assert.equal(deletion.previewDigest, previewDigest, '结项必须绑定本次确认的预览版本');
  assert.equal(deletion.confirmName, projectName);
  assert.equal(deletion.summary, '保留全温验证缺口');
  assert.equal(deletion.categoryOverrides.K001, 'targets');
  assert.deepEqual(deletion.promotePersonalIds, ['K006']);
  assert(deletion.requestId);
  assert(await L('#project').isDisabled());
  assert.equal(await p.evaluate(() => localStorage.getItem('core.last-project') || ''), '');
  assert.equal(await p.evaluate(() => window.__awHasDraft()), false);

  stage = '无活跃项目时浏览本机存档与待核复用';
  const personal = L('.archive-layout [data-do=restoreArchiveCard][data-library=personal]');
  await personal.nth(5).waitFor();
  assert.equal(await L('[data-do=restoreArchiveCard][data-library=project]').count(), 0);
  assert.equal(await L('#archiveCatFilters button').count(), 7);
  assert.equal(await L('#archiveTierSel option').count(), 5);
  for (const label of Object.values(categories)) assert((await L('#archiveCatFilters').innerText()).includes(label));
  assert((await L('.archive-layout').innerText()).includes('本机磁盘校验通过'));
  assert((await L('.archive-layout').innerText()).includes(tiers.unverified_draft));
  const [download] = await Promise.all([p.waitForEvent('download'), L('[data-do=exportArchiveZip]').click()]);
  assert.equal(await download.failure(), null);
  assert.equal(download.suggestedFilename(), '20261228_电源_1234abcd.zip');
  await fit();
  await nav('home');
  await L('#content [data-do=nav][data-key=archive]').filter({ hasText: '1 个已结项项目' }).waitFor();
  assert.equal(await L('#firstProject button').count(), 1);
  await nav('archive');
  await personal.nth(5).waitFor();
  await L('#archiveCatFilters [data-key=rules]').click();
  await personal.nth(1).waitFor({ state: 'detached' });
  await personal.and(L('[data-key=K006]')).waitFor();
  await L('#archiveCatFilters button').first().click();
  await personal.nth(5).waitFor();
  await L('#archiveTierSel').selectOption('unverified_draft');
  await L('[data-do=restoreArchiveCard][data-key=K006]').waitFor({ state: 'detached' });
  await personal.nth(4).waitFor();
  assert.equal(await personal.count(), 5);
  await L('#archiveLookup').fill(projectName + ' 温度扫描 全温验证缺口 k001');
  await personal.nth(1).waitFor({ state: 'detached' });
  await personal.click();
  await personal.and(L('[data-key=K001]:not([data-busy])')).waitFor();
  const interrupted = writes.at(-1);
  await personal.click();
  await L('#toast').filter({ hasText: 'M002' }).waitFor();
  const restore = writes.at(-1);
  assert.equal(restore.action, 'restoreArchivedCard');
  assert.equal(restore.archiveId, archiveId);
  assert.equal(restore.cardId, 'K001');
  assert.equal(restore.library, 'personal');
  assert(!Object.hasOwn(restore, 'projectId'));
  assert(restore.requestId);
  assert.equal(restore.requestId, interrupted.requestId, '网络中断后同一卡片重试须沿用原请求号');
  await p.close();
  console.log('PASS 结项受阻时不可提交，分类微调与个人草稿复制生效，清空活跃项目后可筛选检索六类存档并按待核卡复用。');
}

(async () => {
  const browser = await pw.chromium.launch({ channel: process.env.AW_CHANNEL || 'chrome', headless: true });
  try {
    console.log('Chrome ' + browser.version() + ' · 隔离桌面验收');
    await run(browser);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error('失败阶段 ' + stage + ' · ' + clean(e.stack || e.message));
  if (errors.length) console.error(errors.map(clean));
  process.exitCode = 1;
});
