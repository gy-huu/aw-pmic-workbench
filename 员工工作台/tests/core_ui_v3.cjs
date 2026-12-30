'use strict';
// Driven by core_ui_v3.py. The only inputs are disposable desktop tickets and API readbacks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require('playwright');
const { host, member, sample } = JSON.parse(fs.readFileSync(0, 'utf8'));
const failures = [];
const reserved = [8743, 18743, 18745];
let stage = '隔离桌面登录';

const action = (page, name) => page.locator('[data-do="' + name + '"]:visible').first().click();
const field = (page, name) => page.locator('#panel[open] #panelForm [name="' + name + '"]');
const confirm = (page) => page.locator('#confirmAction').click();
const see = (page, selector, text) => page.locator(selector).filter({ hasText: text }).first().waitFor();
const attrs = (loc, key) => loc.evaluateAll((items, key) => items.map((item) => item.getAttribute(key)), key);
const closed = (p, id) => p.locator(id + '[aria-hidden=true]:not(.open)').waitFor({ state: 'attached' });
const knowledge = '#knowledgeDrawer.open[aria-hidden=false] .ck-root';
const inspector = '#inspector.open[aria-hidden=false] .ci-root';
const widthRow = 'MMN1 · W';
const peakRow = 'VOUT · 最大值';
const rectRow = 'M1_OUT · 边界 bbox';
const parameter = '.ck-layer[data-layer=parameter] .ck-item[data-material="' + sample.review +
  '"][data-name="' + widthRow + '"]';
const output = '#outputs #changeSpot [data-do=inspect][data-key="' + sample.review + '"]';
const indexOf = (name) => {
  const index = sample.rows.findIndex((r) => r.name === name);
  assert(index >= 0, '缺少 API 对照行 ' + name);
  return '[data-index="' + index + '"]';
};
const row = (p, name) => p.locator(inspector + ' button.ci-row' + indexOf(name));
const pass = (msg) => {
  assert.deepEqual(failures, [], 'Chrome 检测到错误或越界访问');
  console.log('PASS ' + msg);
};

async function login(browser, desk) {
  assert.match(desk.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert(!reserved.includes(Number(new URL(desk.origin).port)));
  const ctx = await browser.newContext({
    acceptDownloads: true,
    viewport: { width: 1440, height: 960 }, locale: 'zh-CN', colorScheme: 'dark', serviceWorkers: 'block',
  });
  ctx.setDefaultTimeout(6500);
  await ctx.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.origin === desk.origin || url.protocol === 'blob:') return route.continue();
    failures.push('请求越出本机临时工作台');
    return route.abort();
  });
  ctx.on('request', (req) => {
    if (req.redirectedFrom() && new URL(req.url()).origin !== desk.origin) failures.push('重定向越出工作台');
  });
  await ctx.routeWebSocket('**/*', (ws) => {
    failures.push('工作台意外发起 WebSocket 请求');
    return ws.close();
  });
  ctx.on('console', (msg) => {
    if (msg.type() === 'error') failures.push('控制台 ' + msg.text().slice(0, 150));
  });
  ctx.on('weberror', (event) => failures.push('页面异常 ' + event.error().message));
  ctx.on('response', (r) => {
    if (r.status() >= 400) failures.push('HTTP ' + r.status() + ' ' + new URL(r.url()).pathname);
  });
  await ctx.addInitScript(() => {
    window.themeEvents = [];
    window.addEventListener('aw-themechange', () => window.themeEvents.push(document.documentElement.dataset.theme));
  });
  const p = await ctx.newPage();
  await p.goto(desk.origin + '/entry#' + desk.ticket, { waitUntil: 'commit' });
  await p.waitForURL(desk.origin + '/');
  return p;
}

async function layout(p, width) {
  stage = '响应式布局 ' + width;
  await p.setViewportSize({ width, height: width === 390 ? 844 : 960 });
  const sections = ['#inbox', '#agentBoard', '#outputs', '#captureText'];
  for (const selector of sections) await p.locator(selector).waitFor();
  // Include the lazy comparison rows (in particular the long CSV digest) in overflow checks.
  await p.locator('#changeSpot').scrollIntoViewIfNeeded();
  await p.locator(output + indexOf(peakRow)).waitFor();
  const bounds = await p.evaluate((sections) => ({
    viewport: innerWidth,
    page: document.documentElement.scrollWidth,
    rects: sections.map((sel) => {
      const { x, right, top, width } = document.querySelector(sel).getBoundingClientRect();
      return { x, right, top, width };
    }),
  }), sections);
  assert.equal(bounds.viewport, width);
  assert(bounds.page <= width + 1, '页面宽度 ' + bounds.page + 'px 超过视口 ' + width + 'px');
  for (const [i, r] of bounds.rects.entries()) {
    assert(r.x >= -1 && r.right <= width + 1 && r.width > 0, sections[i] + ' 越界');
    if (i) assert(r.top > bounds.rects[i - 1].top, '主界面区块次序错误');
  }
  if (width === 390) {
    await p.locator(output + indexOf(peakRow)).click();
    await palette(p, 'canvas.ci-wave');
    await p.locator(inspector + ' [data-do=closeDrawer]').click();
    await closed(p, '#inspector');
  }
  pass(width + 'px 下收件箱、AI 工作面板、本轮产出、快速记录顺序与宽度正确。');
}

async function dashboard(p) {
  stage = '收件箱阻塞优先和折叠';
  await p.locator('#captureText').waitFor();
  assert.equal(await p.locator('#project').inputValue(), sample.pid);
  const inbox = p.locator('#inbox .inbox-card:visible');
  const choices = sample.runs.flatMap((r) => r.steps.filter((s) => s.state === 'asking'));
  const more = p.locator('#inboxMore');
  await more.waitFor();
  assert.match(await more.innerText(), /还有\s*1\s*项/);
  assert.deepEqual(await attrs(inbox, 'data-kind'), ['choice', 'choice', 'choice', 'stale']);
  assert.equal(await p.locator('#inbox #choiceSpot .choice-card:visible').count(), choices.length);
  for (const step of choices) {
    const card = p.locator('#choiceSpot .inbox-card[data-kind=choice][data-step="' + step.id + '"]');
    assert((await card.innerText()).includes(step.pendingChoice.question), '选择题归属错误 ' + step.id);
    assert.deepEqual(await attrs(card.locator('input[type=radio]'), 'value'),
      step.pendingChoice.options.map((o) => o.id), '中途选择题的选项不完整');
  }
  assert((await inbox.last().innerText()).includes(sample.stale), '需复查项应指向实际失效规则');
  await more.click();
  await p.locator('#inbox .inbox-card[data-kind=review]').waitFor();
  assert.deepEqual(await attrs(inbox, 'data-kind'), ['choice', 'choice', 'choice', 'stale', 'review']);
  assert.deepEqual(await attrs(inbox, 'data-source'), ['ai', 'ai', 'ai', 'knowledge', 'drawing']);
  assert.deepEqual(await inbox.locator('.inbox-source').allInnerTexts(), ['AI', 'AI', 'AI', '知识', '图纸']);
  pass('三道选择题和需复查规则在前，第五项候选图纸可展开，来源标记正确。');

  stage = '活动工作分组、岗位与产出';
  const groups = p.locator('#agentBoard .agent-group');
  assert.deepEqual((await attrs(groups, 'data-run')).sort(), sample.runs.map((r) => r.id).sort());
  for (const run of sample.runs) {
    const group = p.locator('#agentBoard .agent-group[data-run="' + run.id + '"]');
    assert((await group.innerText()).includes(run.task), '工作名不符');
    const cards = group.locator('.agent-card');
    const actual = await cards.evaluateAll((nodes) => nodes.map((n) => [n.dataset.step, n.dataset.state]));
    assert.deepEqual(actual.sort(), run.steps.map((s) => [s.id, s.state]).sort(), run.task);
    await p.locator('#roles .worker.asking[data-run="' + run.id + '"]').waitFor();
    if (run.steps.some((s) => s.state === 'running')) {
      await p.locator('#roles .worker.working[data-run="' + run.id + '"]').waitFor();
      const live = group.locator('.agent-card[data-state=running]');
      assert((await live.locator('.agent-live').innerText()).trim(), '执行中的岗位应有实时动态');
      assert((await live.locator('.model-label').innerText()).trim(), '岗位应显示使用的模型');
    }
  }
  const done = p.locator('#agentBoard .agent-card[data-state=done]').first();
  const id = await done.getAttribute('data-step');
  await done.click();
  await p.locator('#panel[open] details[open][data-step="' + id + '"]').waitFor();
  await p.locator('#panel [data-do=close]').first().click();
  await p.locator(output + indexOf(widthRow)).waitFor();
  for (const id of sample.drafts) await p.locator('#outputs #newKnowledge [data-card="' + id + '"]').waitFor();
  pass('活动轮次、各岗位状态、候选改动与两份新知识均与 API 一致。');

  stage = '知识漏斗计数和需复查视角';
  const layers = p.locator('#knowledgeFunnel [data-kp]');
  const labels = ['active', 'potential', 'draft', 'stale'];
  assert.deepEqual(await attrs(layers, 'data-kp'), labels);
  const ys = await layers.evaluateAll((nodes) => nodes.map((n) => n.getBoundingClientRect().top));
  assert(ys.every((y, i) => !i || y > ys[i - 1]), '漏斗须从上到下排列');
  assert.deepEqual((await layers.locator('.kp-count').allInnerTexts()).map(Number), labels.map((k) => sample.counts[k]));
  await p.locator('#knowledgeFunnel [data-kp=stale]').click();
  await p.locator(knowledge + '[data-lens=stale] [data-ck-lens=stale][aria-pressed=true]').waitFor();
  await see(p, knowledge + ' .ck-layer[data-layer=standard]', sample.stale);
  pass('漏斗从上到下为现行、潜在、待核、需复查，计数与入口一致。');
}

async function evolution(p) {
  stage = '知识分层、向上引用与未用条目';
  const root = p.locator(knowledge);
  await root.locator('[data-ck-lens=current]').click();
  await root.locator('[data-ck-lens=current][aria-pressed=true]').waitFor();
  assert.deepEqual(await attrs(root.locator('.ck-layer'), 'data-layer'), ['experience', 'standard', 'target', 'parameter']);
  const item = (layer, id) => root.locator('.ck-layer[data-layer=' + layer + '] .ck-item[data-id="' + id + '"]');
  await item('target', sample.target).click();
  assert.equal(await root.getAttribute('data-focus'), sample.target);
  assert.equal(await item('target', sample.target).getAttribute('aria-pressed'), 'true');
  for (const [layer, id] of [['experience', sample.lesson], ['standard', sample.rule]]) {
    assert(await item(layer, id).evaluate((el) => el.classList.contains('ck-on')), layer + ' 引用未高亮');
  }
  await root.locator('.ck-layer[data-layer=experience] .ck-more').first().waitFor();
  assert.equal(await item('experience', sample.unused).count(), 0, '未用经验应折叠');
  await root.locator('.ck-library').waitFor();

  stage = '设计演进、面包屑和返回';
  await root.locator('[data-ck-view=evolution]').click();
  const graph = root.locator('svg.ck-graph');
  const center = graph.locator('.ck-node[data-hop="0"]');
  const first = await center.getAttribute('data-id');
  const trail = root.locator('.ck-trail');
  const initial = await trail.innerText();
  const target = graph.locator('.ck-node[data-hop="1"][data-id][data-ck=focus]').first();
  const next = await target.getAttribute('data-id');
  assert(first && next && first !== next);
  await target.click();
  await graph.locator('.ck-node[data-hop="0"][data-id="' + next + '"]').waitFor();
  assert.notEqual(await trail.innerText(), initial, '面包屑未随图谱焦点更新');
  await root.locator('[data-ck=back]').click();
  await graph.locator('.ck-node[data-hop="0"][data-id="' + first + '"]').waitFor();
  assert.equal(await trail.innerText(), initial);
  await root.locator('[data-ck-view=layers]').click();
  pass('指标回溯到经验与规范，未用条目折叠，图谱焦点和面包屑可往返。');
}

// Inspect actual RGBA values. A transparent or uniformly filled canvas must fail.
// Compare colour sets, not pixel positions, so resizing a canvas cannot by itself pass a theme change.
async function palette(p, selector, prior = '') {
  const full = inspector + ' ' + selector;
  await p.locator(full).waitFor();
  const colours = await p.waitForFunction(({ full, prior }) => {
    const c = document.querySelector(full);
    if (!c?.width || !c.height) return false;
    const pixels = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
    const bins = new Map();
    for (let i = 0; i < pixels.length; i += 4) {
      const rgb = pixels[i + 3] ? (pixels[i] << 16) | (pixels[i + 1] << 8) | pixels[i + 2] : -1;
      bins.set(rgb, (bins.get(rgb) || 0) + 1);
    }
    const ranked = [...bins].sort((a, b) => b[1] - a[1]);
    if (c.width * c.height - ranked[0][1] < 32) return false;
    const key = ranked.filter(([rgb, count]) => rgb >= 0 && count >= 8).slice(0, 8).map(([rgb]) => rgb).sort().join();
    return key && key !== prior && key;
  }, { full, prior }, { polling: 100 });
  const key = await colours.jsonValue();
  await colours.dispose();
  return key;
}

async function panes(p, objectId, prior = []) {
  return Promise.all(['base', 'current'].map((side, i) =>
    palette(p, '.ci-pane[data-side=' + side + '] .dv-root[data-selected-id="' + objectId + '"] canvas.dv-canvas',
      prior[i])));
}

async function inspect(p) {
  stage = '从知识参数打开对照';
  const root = p.locator(knowledge);
  const item = root.locator(parameter);
  await item.click();
  const focus = await item.getAttribute('data-id');
  const lens = await root.getAttribute('data-lens');
  assert.equal(lens, 'current');
  assert(focus && (await root.getAttribute('data-focus')) === focus, '参数未成为焦点');
  await root.locator('.ck-detail [data-ck=inspect]').click();
  await p.locator(inspector).waitFor();
  await closed(p, '#knowledgeDrawer');
  assert.equal(await row(p, widthRow).getAttribute('aria-pressed'), 'true');
  await see(p, inspector + ' .ci-before', /\b4(?:u|µm|μm)?\b/);
  await see(p, inspector + ' .ci-after', /\b6(?:u|µm|μm)?\b/);
  const dark = await panes(p, 'MMN1');
  stage = '版图平移和波形对照';
  await row(p, rectRow).click();
  await panes(p, 'M1_OUT');
  await row(p, peakRow).click();
  await see(p, inspector + ' .ci-before', '1.46');
  await see(p, inspector + ' .ci-after', '1.26');
  await palette(p, 'canvas.ci-wave');
  await p.locator(inspector + ' button.ci-back').click();
  await closed(p, '#inspector');
  await root.locator(parameter + '[aria-pressed=true]').waitFor();
  assert.equal(await root.getAttribute('data-lens'), lens);
  assert.equal(await root.getAttribute('data-focus'), focus);
  await p.keyboard.press('Escape');
  await closed(p, '#knowledgeDrawer');
  pass('知识与对照抽屉互斥，原理图、版图和波形有像素内容，返回后恢复视角与参数焦点。');
  return dark;
}

async function expectTheme(p, scheme, apply) {
  const before = await p.evaluate(() => window.themeEvents.length);
  await apply();
  await p.locator('html[data-theme=' + scheme + ']').waitFor();
  await p.waitForFunction(({ before, scheme }) => window.themeEvents.slice(before).includes(scheme), { before, scheme });
}

async function setTheme(p, value, label, scheme) {
  await p.locator('#routing').click();
  const menu = field(p, 'theme');
  assert.equal(await menu.locator('option[value=' + value + ']').textContent(), label);
  await expectTheme(p, scheme, () => menu.selectOption({ label }));
  assert.equal(await p.evaluate(() => localStorage.getItem('aw.theme')), value);
  await p.locator('#panel [data-do=close]').first().click();
  await p.locator('#panel[open]').waitFor({ state: 'hidden' });
}

async function themes(p, dark) {
  stage = '设置浅色并核对画布配色';
  await setTheme(p, 'light', '浅色', 'light');
  await p.locator(output + indexOf(widthRow)).click();
  assert.equal(await row(p, widthRow).getAttribute('aria-pressed'), 'true');
  await panes(p, 'MMN1', dark);
  await p.keyboard.press('Escape');
  await closed(p, '#inspector');
  stage = '跟随系统实时重绘';
  await setTheme(p, 'system', '跟随系统', 'dark');
  await p.locator(output + indexOf(peakRow)).click();
  assert.equal(await row(p, peakRow).getAttribute('aria-pressed'), 'true');
  const old = await palette(p, 'canvas.ci-wave');
  await expectTheme(p, 'light', () => p.emulateMedia({ colorScheme: 'light' }));
  const light = await palette(p, 'canvas.ci-wave', old);
  await expectTheme(p, 'dark', () => p.emulateMedia({ colorScheme: 'dark' }));
  await palette(p, 'canvas.ci-wave', light);
  await p.locator(inspector + ' [data-do=closeDrawer]').click();
  await closed(p, '#inspector');
  pass('设置浅色与跟随系统均触发 aw-themechange，几何画布配色改变，波形随系统实时重绘。');
}

async function noOffSwitch(p) {
  const forbidden = /(?:关闭|停止|禁用|取消|解散)(?:团队|协同|协作)|(?:改为|切换为|转为|转回)个人/;
  const controls = p.locator('button, label, a, [role=switch], [aria-pressed]');
  assert.equal(await controls.filter({ hasText: forbidden }).count(), 0, '团队项目不可转回个人项目');
  assert.equal(await p.locator('[data-do=teamOff], [data-do=teamDisable], [data-do=teamToggle], ' +
    '[data-do=teamClose], [name=projectType], .team-room [role=switch]').count(), 0);
}

async function team(a, b) {
  stage = '团队项目单选与自动开房';
  await action(a, 'project');
  await field(a, 'name').fill(sample.team);
  await field(a, 'goal').fill('核对团队退出时的职责归还。');
  const form = a.locator('#panelForm');
  assert(await form.getByRole('radio', { name: '个人项目' }).isChecked());
  await form.getByRole('radio', { name: '团队项目' }).check();
  await confirm(a);
  assert.equal(await field(a, 'ip').inputValue(), '127.0.0.1');
  assert.equal(await field(a, 'port').inputValue(), '0');
  await field(a, 'name').fill('李工');
  const domains = ['layout', 'verification'];
  for (const key of domains) await form.locator('[name=domains][value=' + key + ']').uncheck();
  await confirm(a);
  await see(a, '#teamBadge', /团队项目\s*·\s*1\s*人/);
  await a.locator('.team-room').waitFor();
  await noOffSwitch(a);
  assert.equal(await a.locator('[data-do=teamLeave]').count(), 0, '主机不能退出团队');
  await action(a, 'teamInvite');
  const code = await a.locator('#teamCode').inputValue();
  const invite = /^AW12@127\.0\.0\.1:(\d+)\/R-[a-f0-9]{32}\/[a-f0-9]{32}$/.exec(code);
  assert(invite && !reserved.includes(Number(invite[1])), '配对码必须指向隔离临时端口');
  await a.locator('#panel [data-do=close]').first().click();

  stage = '另一桌面加入团队并认领版图和验证域';
  await b.locator('#teamBadge').click();
  await action(b, 'teamJoin');
  await field(b, 'code').fill(code);
  await confirm(b);
  await field(b, 'name').fill('钱工');
  for (const key of domains) await b.locator('#panelForm [name=domains][value=' + key + ']').check();
  await confirm(b);
  const seat = (p, name) => p.locator('.team-seat').filter({ hasText: name }).locator('p');
  for (const p of [a, b]) {
    await see(p, '#teamBadge', /团队项目\s*·\s*2\s*人/);
    await seat(p, '钱工').filter({ hasText: /版图设计.*验证与测试/ }).waitFor();
    assert.doesNotMatch(await seat(p, '李工').innerText(), /版图设计|验证与测试/);
    await noOffSwitch(p);
  }
  pass('团队项目自动进入主机设置，另一桌面用配对码认领两域，双方均显示团队项目 · 2 人。');

  stage = '成员默认退出、域归还与历史';
  const leave = b.locator('[data-do=teamLeave]');
  assert.match(await leave.innerText(), /退出团队/);
  await leave.click();
  assert.equal(await field(b, 'to').inputValue(), '', '必须默认交回主机');
  const [reply] = await Promise.all([
    b.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/core' &&
      r.request().postDataJSON().action === 'collabLeave'),
    confirm(b),
  ]);
  assert(reply.ok() && !Object.hasOwn(reply.request().postDataJSON(), 'to'), '默认退出须省略 to');
  await see(a, '#teamBadge', /团队项目\s*·\s*1\s*人/);
  await seat(a, '李工').filter({ hasText: /版图设计/ }).filter({ hasText: /验证与测试/ }).waitFor();
  assert.equal(await a.locator('.team-seat').count(), 1);
  await see(a, '.team-history [data-event=joined]', /钱工\s*加入团队/);
  await see(a, '.team-history [data-event=left]', /钱工\s*退出团队/);
  await noOffSwitch(a);
  pass('退出默认交回主机，团队页保留加入和退出历史，没有关闭团队或转回个人的开关。');
}

// Collect visual differences so a font regression cannot hide a missing clamp.
// Missing screens and failed interactions still stop the run.
let differences = 0;
function visual(ok, message) {
  if (ok) return;
  differences++;
  console.error('FAIL', stage, message);
}

async function fontCeiling(p, selector, limit) {
  const titles = p.locator(selector + ':visible');
  await titles.first().waitFor();
  const size = await titles.evaluateAll((nodes) =>
    Math.max(...nodes.map((el) => parseFloat(getComputedStyle(el).fontSize))));
  visual(size > 0 && size <= limit, selector + ' 最大字号 ' + size + 'px，要求 ≤ ' + limit + 'px');
}

async function systemTheme(p, scheme) {
  // themes() left the workspace following the system. Reapplying the same
  // preference doesn't fire a change event, so wait for the effective theme.
  await p.emulateMedia({ colorScheme: scheme });
  await p.locator('html[data-theme=' + scheme + ']').waitFor();
}

async function noOverflow(p, width) {
  const [viewport, page] = await p.evaluate(() => [innerWidth, document.documentElement.scrollWidth]);
  assert.equal(viewport, width);
  visual(page <= viewport + 1, '页面宽度 ' + page + 'px 超过视口 ' + viewport + 'px');
}

async function entryGeometry(p, scheme) {
  stage = scheme + ' · 登录页 1440px';
  const entry = await p.context().newPage();
  try {
    await entry.emulateMedia({ colorScheme: scheme });
    await entry.goto(host.origin + '/entry'); // No ticket, so login cannot race the measurement.
    await fontCeiling(entry, '#loginTitle', 25);
    const header = await entry.locator('header > div').boundingBox();
    const section = await entry.locator('section').boundingBox();
    const delta = Math.abs(header.x - section.x);
    visual(delta <= 2, '页头和主体左边缘相差 ' + delta + 'px，要求 ≤ 2px');
  } finally {
    await entry.close();
  }
}

async function homeGeometry(p, scheme) {
  await p.locator('#changeSpot').scrollIntoViewIfNeeded();
  await p.locator(output + indexOf(widthRow)).waitFor();
  for (const width of [390, 820, 900, 1440]) {
    stage = scheme + ' · 首页 ' + width + 'px';
    await p.setViewportSize({ width, height: width === 390 ? 844 : 960 });
    await noOverflow(p, width);
    const columns = await p.locator('#outputs .output-columns > *:visible').evaluateAll((nodes) =>
      nodes.map((el) => el.getBoundingClientRect().toJSON()));
    assert.equal(columns.length, 2, '本轮产出须包含图纸和知识');
    const [left, right] = columns;
    if (width <= 820) {
      visual(right.top >= left.bottom - 1 && Math.abs(left.x - right.x) <= 2,
        '本轮产出应单列上下堆叠');
      continue;
    }
    const cards = await p.locator('#choiceSpot .choice-card:visible').evaluateAll((nodes) => nodes.map((el) => {
      const title = el.querySelector('h3');
      const stem = title.getBoundingClientRect();
      const options = el.querySelector('fieldset').getBoundingClientRect();
      const style = getComputedStyle(title);
      const net = stem.width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
        - parseFloat(style.borderLeftWidth) - parseFloat(style.borderRightWidth);
      return { net, ratio: options.width / stem.width, beside: options.left >= stem.right - 1 };
    }));
    assert(cards.length, '没有可测量的选择题');
    if (width === 900) {
      const narrowest = Math.min(...cards.map((c) => c.net));
      visual(narrowest >= 280, '最窄题干 ' + narrowest.toFixed(2) + 'px，要求 ≥ 280px');
      continue;
    }
    const ratio = left.width / right.width;
    const sideBySide = left.right <= right.left + 1 && left.top < right.bottom && right.top < left.bottom;
    visual(sideBySide && ratio >= 1.35 && ratio <= 1.85,
      '本轮产出左/右宽比 ' + ratio.toFixed(3) + '，要求 [1.35, 1.85]');
    visual(cards.every((c) => c.beside && c.ratio >= 1.35 && c.ratio <= 1.95),
      '选项/题干宽比 ' + cards.map((c) => c.ratio.toFixed(3)).join(', ') + '，要求 [1.35, 1.95]');
    await fontCeiling(p, '#breadcrumb b', 16);
    await fontCeiling(p, '.dash-heading h2', 17);
    await fontCeiling(p, '#choiceSpot .choice-card h3', 16);
    const centers = await p.locator('#breadcrumb:visible, #routing:visible, [data-do=refresh]:visible').evaluateAll((nodes) =>
      nodes.map((el) => {
        const box = el.getBoundingClientRect();
        return box.y + box.height / 2;
      }));
    assert.equal(centers.length, 3);
    const offset = Math.max(...centers) - Math.min(...centers);
    visual(offset <= 2.5, '面包屑、设置、刷新中心高度差 ' + offset + 'px，要求 ≤ 2.5px');
  }
}

async function oneClose(p, drawer, inner) {
  // The host can drop data-do while its old close button still occupies space.
  const buttons = p.locator(drawer + ' > .drawer-close:visible, ' + drawer + ' ' + inner + ':visible');
  const actions = p.locator(drawer + ' [data-do=closeDrawer]:visible');
  visual(await buttons.count() === 1 && await actions.count() === 1, drawer + ' 须恰有一个可见关闭按钮');
}

async function drawerGeometry(p, scheme) {
  stage = scheme + ' · 快速对照 1440px';
  await p.locator(output + indexOf(widthRow)).click();
  await fontCeiling(p, '#inspector .ci-root .ci-values', 18.5);
  const { width } = await p.locator('#inspector').boundingBox();
  visual(width >= 760 && width <= 1045, '对照抽屉宽 ' + width + 'px，要求 [760, 1045]px');
  await oneClose(p, '#inspector', '.ci-close');
  await p.keyboard.press('Escape');
  await closed(p, '#inspector');

  stage = scheme + ' · 知识抽屉 1440px';
  await p.locator('#knowledgeFunnel [data-kp=active]').click();
  const root = p.locator('#knowledgeDrawer');
  await root.locator('[data-ck-view=evolution]').click();
  await root.locator('.ck-map').waitFor();
  await root.locator('.ck-inspector').waitFor();
  const map = await root.locator('.ck-map').boundingBox();
  const detail = await root.locator('.ck-inspector').boundingBox();
  visual(map.width >= 660 && detail.width >= 320 && map.x + map.width <= detail.x + 1,
    '演进图/右栏宽 ' + map.width.toFixed(2) + '/' + detail.width.toFixed(2) + 'px，要求左右排列且分别 ≥ 660/320px');
  await root.locator('[data-ck-view=layers]').click();
  await root.locator('.ck-layer').first().waitFor();
  await oneClose(p, '#knowledgeDrawer', '.ck-close');
  const centers = await root.locator('.ck-layer:visible').evaluateAll((layers) => layers.map((layer) => {
    const rect = layer.getBoundingClientRect();
    return rect.left + rect.width / 2;
  }));
  assert.equal(centers.length, 4);
  const offset = Math.max(...centers) - Math.min(...centers);
  visual(offset <= 2.5, '四层盒水平中心相差 ' + offset + 'px，要求 ≤ 2.5px');
  // A centered layer can still have a half-glyph shift if only the leading
  // edge of its arrow is at 50%. Include both CSS translation mechanisms.
  const arrows = await root.locator('.ck-layer + .ck-layer').evaluateAll((layers) => layers.map((layer) => {
    const arrow = getComputedStyle(layer, '::before');
    if (!arrow.content.includes('↓') || arrow.position !== 'absolute') return 0;
    const width = parseFloat(arrow.width);
    const [translate] = arrow.translate.split(' ');
    const shift = (parseFloat(translate) || 0) * (translate.endsWith('%') ? width / 100 : 1);
    const tx = arrow.transform === 'none' ? 0 : new DOMMatrixReadOnly(arrow.transform).m41;
    const center = layer.clientLeft + parseFloat(arrow.left) + parseFloat(arrow.marginLeft) + width / 2 + shift + tx;
    return Math.abs(center - layer.getBoundingClientRect().width / 2);
  }));
  const drift = Math.max(0, ...arrows);
  visual(drift <= 2.5, '层间箭头偏离水平中心 ' + drift.toFixed(2) + 'px，要求 ≤ 2.5px');
  await p.keyboard.press('Escape');
  await closed(p, '#knowledgeDrawer');
}

async function longFeedback(p) {
  stage = '提交百字图纸标题和 2200 字退回意见';
  const title = '镜像支路启动边界验证'.repeat(10);
  const note = '请核对空载与额定负载下的启动峰值并补充波形。'.repeat(100);
  assert.equal(title.length, 100);
  assert.equal(note.length, 2200);
  await p.locator('#nav [data-key=review]').click();
  await action(p, 'newReview');
  await field(p, 'subject').fill('长文本验收');
  await field(p, 'title').fill(title);
  await field(p, 'summary').fill('合成启动波形的复验说明。');
  await field(p, 'attested').check();
  await confirm(p);
  const review = p.locator('#reviewPage');
  await review.getByRole('textbox', { name: '本版意见' }).fill(note);
  await review.getByRole('checkbox', { name: /我已核对材料/ }).check();
  await review.getByRole('button', { name: '退回修订', exact: true }).click();
  const open = p.locator('[data-do=reviewOpen]').filter({ hasText: title.slice(0, 10) });
  await open.waitFor();

  for (const scheme of ['light', 'dark']) {
    await systemTheme(p, scheme);
    for (const width of [1440, 900, 390]) {
      stage = scheme + ' · 长标题列表 ' + width + 'px';
      await p.setViewportSize({ width, height: width === 390 ? 844 : 960 });
      await noOverflow(p, width);
      // Reopen at each width so a previous expansion cannot mask a missing default clamp.
      await open.click();
      stage = scheme + ' · 审阅反馈 ' + width + 'px';
      await review.locator('h1').filter({ hasText: title }).waitFor();
      const feedback = review.locator('.cr-feedback').filter({ hasText: note.slice(0, 22) });
      const prose = feedback.locator('.cr-prose');
      await prose.scrollIntoViewIfNeeded();
      await noOverflow(p, width);
      const before = (await prose.boundingBox()).height;
      visual(before > 0 && before < 180, '反馈默认高度 ' + before + 'px，要求 < 180px');
      const expand = feedback.locator('[aria-expanded="false"]:visible');
      if (await expand.count() === 1) {
        await expand.click();
        await feedback.locator('[aria-expanded="true"]:visible').waitFor();
        await prose.scrollIntoViewIfNeeded();
        const after = (await prose.boundingBox()).height;
        visual(after > before + 36, '展开反馈高度变化不足 ' + before + ' → ' + after + 'px');
        assert((await prose.textContent()).includes(note), '展开后须保留完整的 2200 字意见');
        await noOverflow(p, width);
      } else {
        visual(false, '该条反馈缺少唯一可见的 aria-expanded="false" 展开按钮');
      }
      await review.getByRole('button', { name: '返回', exact: true }).click();
      await open.waitFor();
    }
  }
}

async function softBugs(p) {
  stage = '返回个人项目检查视觉契约';
  await p.locator('#project').selectOption(sample.pid);
  await p.locator('#choiceSpot .choice-card h3').first().waitFor();
  assert.equal(await p.locator('#project').inputValue(), sample.pid);
  for (const scheme of ['dark', 'light']) {
    await systemTheme(p, scheme);
    await entryGeometry(p, scheme);
    await homeGeometry(p, scheme);
    await drawerGeometry(p, scheme);
    stage = scheme + ' · 业务页标题 1440px';
    await p.locator('#nav [data-key=memory]').click();
    await fontCeiling(p, '#content h1', 22);
    await p.locator('#nav [data-key=home]').click();
  }
  await longFeedback(p);
  stage = '视觉与长文本验收';
  assert.equal(differences, 0, '以上共 ' + differences + ' 项视觉偏差');
  pass('深浅主题下分栏、抽屉、字号与对齐符合要求，百字标题和 2200 字反馈可限幅展开且无横向溢出。');
}

async function planAndIndependentVerify(a, b) {
  stage = '双桌面真实联调：整体验证席位不锁本机后仿、AI细化方案与随单回传审批';
  for (const p of [a, b]) await p.setViewportSize({ width: 1440, height: 960 });
  await action(a, 'project');
  await field(a, 'name').fill('PRM后仿微调协同');
  await field(a, 'goal').fill('输入 40~60V，输出 48V，严控启动过冲。');
  await a.locator('#panelForm').getByRole('radio', { name: '团队项目' }).check();
  await confirm(a);
  await see(a, '#panelForm', /本机独立验证|不受此席位锁定/);
  await field(a, 'name').fill('李工');
  await a.locator('#panelForm [name=domains][value=layout]').uncheck();
  await confirm(a);
  await see(a, '#teamBadge', /团队项目\s*·\s*1\s*人/);
  await action(a, 'teamInvite');
  const code = await a.locator('#teamCode').inputValue();
  await a.locator('#panel [data-do=close]').first().click();

  await action(b, 'project');
  await field(b, 'name').fill('版图本机工作区');
  await field(b, 'goal').fill('版图与后仿独立自验。');
  await confirm(b);
  await b.locator('#teamBadge').click();
  await action(b, 'teamJoin');
  await field(b, 'code').fill(code);
  await confirm(b);
  await see(b, '#panelForm', /本机独立验证|不受此席位锁定/);
  await field(b, 'name').fill('钱工');
  await b.locator('#panelForm [name=domains][value=layout]').check();
  await confirm(b);
  await see(b, '#teamBadge', /团队项目\s*·\s*2\s*人/);
  await see(a, '#teamBadge', /团队项目\s*·\s*2\s*人/);

  const preGeo = JSON.stringify({
    schema: 'aw.design.geometry.v1',
    schematic: { bbox: [0, 0, 80, 50], instances: [{ id: 'CC1', name: 'CC1', master: 'CAP', bbox: [20, 15, 50, 35],
      params: { c: '12p' }, pins: [{ name: 'P', net: 'VOUT', x: 20, y: 25 }],
      shapes: [{ id: 's1', type: 'rect', layer: 'symbol', bbox: [20, 15, 50, 35] }] }] },
  });
  await a.locator('#nav [data-key=review]').click();
  await action(a, 'newReview');
  await field(a, 'subject').fill('PRM功率级');
  await field(a, 'title').fill('电路 V1 · 前仿基线');
  await field(a, 'summary').fill('40~60V 转 48V 前仿基线，补偿电容 12 pF。');
  await a.locator('#panelForm [data-do=addRow][data-key=changes]').click();
  const cRow = a.locator('#rows-changes [data-row=changes]').first();
  await cRow.locator('[name=name]').fill('Cc');
  await cRow.locator('[name=before]').fill('10');
  await cRow.locator('[name=after]').fill('12');
  await cRow.locator('[name=unit]').fill('pF');
  await cRow.locator('[name=why]').fill('前仿初调');
  await a.locator('#panelForm [data-do=addRow][data-key=checks]').click();
  const kRow = a.locator('#rows-checks [data-row=checks]').first();
  await kRow.locator('[name=name]').fill('启动过冲');
  await kRow.locator('[name=status]').selectOption('passed');
  await kRow.locator('[name=detail]').fill('前仿峰值 52.4 V');
  await field(a, 'geometryFile').setInputFiles({ name: 'pre.json', mimeType: 'application/json', buffer: Buffer.from(preGeo) });
  await field(a, 'waveFile').setInputFiles({ name: 'pre.csv', mimeType: 'text/csv',
    buffer: Buffer.from('time [us],VOUT [V]\n0,0\n1,52.4\n2,48.0\n') });
  await field(a, 'attested').check();
  await confirm(a);
  await a.locator('#reviewPage .cr-note').fill('前仿基线交接版图。');
  await a.locator('#reviewPage .cr-consent').check();
  await a.locator('#reviewPage .cr-share').check();
  await a.locator('#reviewPage [data-review=approve]').click();
  await see(a, '.tile[data-review]', '当前接收版');

  await a.locator('#nav [data-key=team]').click();
  await action(a, 'teamNew');
  await field(a, 'title').fill('完成 PRM 版图与后仿核对');
  await field(a, 'body').fill('请完成版图并核对 48V 启动过冲。');
  await field(a, 'acceptance').fill('后仿过冲 ≤ 50 V。');
  await confirm(a);
  await see(b, '.team-demand', '完成 PRM 版图与后仿核对');

  // 钱工仅持版图域（验证与测试域在李工手中），仍在本地自由派生电路微调+独立后仿沙盒，且暂不同步主线。
  await b.locator('#nav [data-key=review]').click();
  await see(b, '.tile[data-review]', '电路 V1 · 前仿基线');
  await b.locator('.tile[data-review] [data-do=reviewOpen]').first().click();
  await b.locator('#reviewPage .cr-rail [data-review=forkSandbox]').click();
  assert.equal(await field(b, 'domain').inputValue(), 'circuit');
  assert.equal(await field(b, 'subject').inputValue(), 'PRM功率级');
  await b.locator('#rows-changes [data-row=changes] [name=after]').fill('16');
  await b.locator('#rows-changes [data-row=changes] [name=why]').fill('抵消走线寄生抑制后仿过冲');
  await b.locator('#rows-checks [data-row=checks] [name=status]').selectOption('passed');
  await b.locator('#rows-checks [data-row=checks] [name=detail]').fill('本机独立后仿峰值 48.8 V');
  await field(b, 'waveFile').setInputFiles({ name: 'post.csv', mimeType: 'text/csv',
    buffer: Buffer.from('time [us],VOUT [V]\n0,0\n1,48.8\n2,48.0\n') });
  await confirm(b);
  await b.locator('#reviewPage .cr-sandboxCompare .ci-wave').waitFor();
  await see(b, '#reviewPage .cr-checks', '本机独立后仿峰值 48.8 V');
  await b.locator('#reviewPage [data-review=close]').click();
  await b.locator('.sandbox-tile').first().waitFor();
  assert.equal(await a.locator('.team-demand [data-do=teamAdoptSketch]').count(), 0, '未回复前主线与负责人对话不产生扰动');

  // 钱工在「技术与研发」输入粗略想法 → 真实后端 AI 细化 → 模板修补 → 携带后仿沙盒依据预览工作包。
  await b.locator('#nav [data-key=flow]').click();
  const basisSelect = b.locator('#flowForm [name=basis]');
  const sbOption = await basisSelect.locator('option').evaluateAll((opts) =>
    opts.find((o) => o.value.endsWith('|sandbox'))?.value || '');
  assert(sbOption.startsWith('S-'), '工程参考材料应列出本机验证/微调沙盒');
  await basisSelect.selectOption(sbOption);
  await b.locator('#roughIdea').fill('版图完成后独立后仿发现需将 Cc 微调到 16pF，请整理复验与极端温漂排查方案');
  await b.locator('#draftPlanBtn').click();
  await see(b, '#planSummary', 'synthetic-planner');
  assert.match(await b.locator('#flowForm [name=task]').inputValue(), /16pF/);
  await b.locator('#planTweak').fill('模板兜底并补充 -40~125°C 复验');
  await b.locator('#draftPlanBtn').click();
  await see(b, '#planSummary', '离线模板草稿');
  assert.match(await b.locator('#flowForm [name=task]').inputValue(), /-40~125°C/);
  for (const width of [1440, 390, 1440]) {
    await b.setViewportSize({ width, height: width === 390 ? 844 : 960 });
    await noOverflow(b, width);
  }
  await b.locator('#preview').click();
  await see(b, '#panel[open]', 'Cc = 12 → 16 pF');
  await b.locator('#panel [data-do=close]').first().click();

  // 钱工确认效果后，在原协同需求单直接留言附带本机后仿微调稿回传电路负责人李工审批合入电路 V2。
  await b.locator('#nav [data-key=team]').click();
  await b.locator('.team-demand [data-op=comment]').click();
  const sbId = sbOption.split('|')[0];
  await field(b, 'sandboxId').selectOption(sbId);
  await field(b, 'note').fill('独立后仿验证通过，微调 Cc=16pF 峰值降至 48.8V，请审批更新至电路主线。');
  await confirm(b);

  await see(a, '.team-demand [data-do=teamAdoptSketch]', '采纳示意建本域候选');
  await a.locator('.team-demand [data-do=teamAdoptSketch]').click();
  assert.equal(await a.locator('#rows-changes [data-row=changes] [name=after]').inputValue(), '16');
  assert.equal(await a.locator('#rows-checks [data-row=checks] [name=detail]').inputValue(), '本机独立后仿峰值 48.8 V');
  await field(a, 'adoptSketchGeometry').check();
  await field(a, 'attested').check();
  await confirm(a);
  await see(a, '#reviewPage .cr-header', '候选 V2');
  await see(a, '#reviewPage .cr-wave [data-review=max]', '48.8 V');
  await a.locator('#reviewPage .cr-note').fill('已复核版图独立后仿波形与 Cc=16pF 微调，批准合入项目主体 V2。');
  await a.locator('#reviewPage .cr-consent').check();
  await a.locator('#reviewPage .cr-share').check();
  await a.locator('#reviewPage [data-review=approve]').click();
  await see(a, '.tile[data-review]', 'V2');
  await b.locator('#nav [data-key=review]').click();
  await see(b, '.tile[data-review]', 'V2');
  pass('真实双工作台闭环：AI 细化修补任务 + 不锁本机独立后仿与电路微调 + 随需求回复附稿 + 电路负责人采纳附件审批合入 V2。');

  stage = '双桌面真实联调：本人知识跨项目复用、项目知识AI查重冲突通知上传者补细节与结合升版全员同步';
  const teamPidB = await b.locator('#project').inputValue();
  const soloPidB = await b.locator('#project option').evaluateAll((opts) =>
    opts.find((o) => o.textContent.includes('版图本机工作区'))?.value || '');
  assert(soloPidB && soloPidB !== teamPidB, '应能切回版图本机独立项目');
  b.once('dialog', (d) => d.accept());
  await b.locator('#project').selectOption(soloPidB);
  await see(b, '#breadcrumb', '版图本机工作区');
  await b.locator('#nav [data-key=memory]').click();
  await action(b, 'newPersonalCard');
  await field(b, 'kind').selectOption('lesson');
  await field(b, 'title').fill('低温冷启动过冲裕量经验');
  await field(b, 'body').fill('启动过冲 ≤ 53 V。');
  await field(b, 'active').check();
  await confirm(b);
  await see(b, '#tiles', /M001[\s\S]*低温冷启动过冲裕量经验/);

  // 切回团队项目：M001 本人知识自动跨项目可见，且不会外发给主机李工。
  await b.locator('#project').selectOption(teamPidB);
  await see(b, '#breadcrumb', 'PRM后仿微调协同');
  await b.locator('#nav [data-key=memory]').click();
  await see(b, '#tiles', /M001[\s\S]*低温冷启动过冲裕量经验/);
  await a.locator('#nav [data-key=memory]').click();
  assert.equal(await a.locator('#tiles').filter({ hasText: 'M001' }).count(), 0, '本人知识严禁自动外泄给同事');

  // 主机李工新建项目知识（默认自动共享同步，无需再手动勾选 shared）。
  await action(a, 'newCard');
  await field(a, 'kind').selectOption('rule');
  await field(a, 'title').fill('PRM启动过冲统一规范');
  await field(a, 'body').fill('启动过冲 ≤ 50 V。');
  await field(a, 'active').check();
  await confirm(a);
  await see(a, '#tiles', /K00\d[\s\S]*PRM启动过冲统一规范/);
  await see(b, '#tiles', /PRM启动过冲统一规范/);

  // 钱工将 M001 转入项目知识：首次转化强制存为待核草稿；再打开待核稿提报提案，AI 查重检出与 K001 冲突并通知钱工补充细节。
  const mTile = b.locator('#tiles [data-card]').filter({ hasText: 'M001' });
  const mTitle = (await mTile.locator('h3').innerText()).trim();
  await mTile.locator('[data-do=promoteCard]').click();
  await b.locator('#auditCardBtn').click();
  await see(b, '#cardAuditBox', /存在冲突/);
  assert(await field(b, 'active').isDisabled(), '首次跨库转化应强制锁定为待核草稿');
  await confirm(b);
  const promotedTile = b.locator('#tiles [data-card][data-library=project]').filter({ hasText: mTitle }).first();
  await promotedTile.waitFor();
  await promotedTile.locator('[data-do=edit]').click();
  await field(b, 'reason').fill('核对项目工况后提报入库提案');
  await field(b, 'active').check();
  await confirm(b);
  await b.locator('#nav [data-key=home]').click();
  await see(b, '#inbox', /需补充知识细节/);
  await b.locator('#inbox [data-do=teamProposalFocus]').first().click();
  await b.locator('[data-do=teamProposalSupplement]').first().click();
  await field(b, 'scope').fill('仅限 -40°C 冷启动瞬态前 10us，常温稳态仍按 K001 ≤ 50V');
  await field(b, 'note').fill('已补充 -40°C 冷启动瞬态适用工况边界');
  await confirm(b);

  // 补充细节后冲突消解转入 pending，主机李工收件箱收到待合入提醒，选择结合至原规范卡升级为 R2 并全员同步！
  await a.locator('#nav [data-key=home]').click();
  await see(a, '#inbox', /待合入项目知识/);
  await a.locator('#inbox [data-do=teamProposalFocus]').first().click();
  await a.locator('[data-do=teamProposalDecide][data-decision=approve]').first().click();
  const kOption = await field(a, 'targetId').locator('option').evaluateAll((opts) =>
    opts.find((o) => o.textContent.includes('PRM启动过冲统一规范'))?.value || '');
  assert(kOption.startsWith('K-'), '负责人结合弹窗应列出既有共享项目知识');
  await field(a, 'targetId').selectOption(kOption);
  await field(a, 'title').fill('PRM启动过冲统一规范');
  await field(a, 'body').fill('常温及稳态启动过冲 ≤ 50 V；-40°C 冷启动瞬态前 10us 允许启动过冲 ≤ 53 V。');
  await field(a, 'note').fill('已确认补充的冷启动瞬态边界，结合合入 R2 同步全员。');
  await confirm(a);

  await a.locator('#nav [data-key=memory]').click();
  await see(a, '#tiles', /PRM启动过冲统一规范/);
  await a.locator('#tiles [data-card]').filter({ hasText: 'PRM启动过冲统一规范' }).locator('[data-do=card]').first().click();
  await see(a, '#panelForm', /53 V/);
  await a.locator('#panel [data-do=close]').first().click();
  await b.locator('#nav [data-key=memory]').click();
  await see(b, '#tiles', /PRM启动过冲统一规范/);
  await b.locator('#tiles [data-card]').filter({ hasText: 'PRM启动过冲统一规范' }).locator('[data-do=card]').first().click();
  await see(b, '#panelForm', /53 V/);
  await b.locator('#panel [data-do=close]').first().click();
  await see(b, '#tiles', /M001[\s\S]*低温冷启动过冲裕量经验/);
  for (const width of [1440, 390, 1440]) {
    await b.setViewportSize({ width, height: width === 390 ? 844 : 960 });
    await noOverflow(b, width);
  }
  pass('真实双工作台闭环：本人知识 M001 跨项目复用不外泄 + 转入项目知识 AI 查重检出冲突 + 收件箱通知上传者补充细节 + 主机结合合入 K001 R2 全员自动同步。');
}

async function docIngestAndArchive(b) {
  stage = '真实 DOCX/PDF 保守解析提取 + 结项六类分门别类存档 + 离线包导出与跨项目待核复用';
  await action(b, 'project');
  await b.locator('#panelForm [data-doc-upload=project]').setInputFiles({
    name: 'LDO指标规格书.docx',
    mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    buffer: Buffer.from(sample.docxBase64, 'base64'),
  });
  await see(b, '#panelForm .doc-ingest-preview', /输出电压精度/);
  assert.equal(await field(b, 'name').inputValue(), 'LDO交付规格书');
  assert.match(await field(b, 'goal').inputValue(), /静态电流[\s\S]*12 uA/);
  const docxChecked = await b.locator('#panelForm [name=ingestCard]:checked').count();
  assert(docxChecked >= 3, '真实 DOCX 应提取出多条待核指标与约束卡');
  await confirm(b);
  await see(b, '#breadcrumb', 'LDO交付规格书');

  await b.locator('#nav [data-key=memory]').click();
  await b.locator('#libraryFilters [data-key=project]').click();
  await see(b, '#tiles', /待核/);
  assert.equal(await b.locator('#tiles [data-library=project] .chip.ok').filter({ hasText: /^现行$/ }).count(), 0,
    '从文档提取的所有卡片必须保守保持待核草稿，绝不自动转现行');

  // 上传真实 FlateDecode PDF 规格文件到「技术与研发」自动整理细节方案并收录待核指标。
  await b.locator('#nav [data-key=flow]').click();
  await b.locator('#planDocInput').setInputFiles({
    name: 'PSRR交付需求.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from(sample.pdfBase64, 'base64'),
  });
  await see(b, '#planSummary', /TBD/i);
  assert.match(await b.locator('#flowForm [name=task]').inputValue(), /PSRR[\s\S]*65 dB/);
  await b.locator('#planSummary [data-do=importPlanDocCards]').click();
  await see(b, '#toast', /待核/);

  // 人工核实其中 1 条硬约束升级为现行工作规范，其余提取项保持待核，验证归档时严格区分核对层级。
  await b.locator('#nav [data-key=memory]').click();
  await b.locator('#libraryFilters [data-key=project]').click();
  await b.locator('#tiles [data-library=project] [data-do=edit]').first().click();
  await field(b, 'kind').selectOption('rule');
  await field(b, 'scope').fill('-40~125°C 全温与全工艺角签核');
  await field(b, 'source').fill('LDO指标规格书.docx · [段落 3]');
  await field(b, 'reason').fill('人工复核签核规则与原文一致');
  await field(b, 'active').check();
  await confirm(b);
  await see(b, '#tiles [data-library=project] .chip.ok', /^现行$/);

  // 结项归档并删除该项目：同时将已核实规范复制一份到本人知识（待核通用草稿），随后自动进入「本机知识存档」。
  await action(b, 'archiveProject');
  await see(b, '#panelForm .archive-review', /已核实现行/);
  await see(b, '#panelForm .archive-review', /未核草稿·仅备查/);
  await b.locator('#panelForm [name=promotePersonal]').first().check();
  await field(b, 'confirmName').fill('LDO交付规格书');
  await confirm(b);
  await b.locator('#nav [data-key=archive][aria-current=page]').waitFor();
  await see(b, '#archiveDetail', /LDO交付规格书[\s\S]*本机磁盘校验通过/);
  await see(b, '#archiveDetail', /设计规范与边界约束/);
  await see(b, '#archiveDetail', /未核草稿·仅备查/);

  // 下载离线存档 ZIP 包，并将一条存档卡片按「待核草稿」引入「版图本机工作区」项目。
  const [zipDownload] = await Promise.all([
    b.waitForEvent('download'),
    b.locator('#archiveDetail [data-do=exportArchiveZip]').click(),
  ]);
  assert.equal(await zipDownload.failure(), null);
  assert.match(zipDownload.suggestedFilename(), /^\d{8}_LDO交付规格书_[a-f0-9]{8}\.zip$/);

  const soloPid = await b.locator('#project option').evaluateAll((opts) =>
    opts.find((o) => o.textContent.includes('版图本机工作区'))?.value || '');
  assert(soloPid, '活跃项目列表中应仍保留版图本机工作区，且已删除 LDO交付规格书');
  if ((await b.locator('#project').inputValue()) !== soloPid) {
    await b.locator('#project').selectOption(soloPid);
    await see(b, '#breadcrumb', '版图本机工作区');
    await b.locator('#nav [data-key=archive]').click();
    await see(b, '#archiveDetail', /LDO交付规格书/);
  }
  await b.locator('#archiveDetail [data-do=restoreArchiveCard][data-library=project]').first().click();
  await see(b, '#toast', /已作为待核草稿/);
  await b.locator('#nav [data-key=memory]').click();
  await see(b, '#tiles', /待核/);
  for (const width of [1440, 390, 1440]) {
    await b.setViewportSize({ width, height: width === 390 ? 844 : 960 });
    await noOverflow(b, width);
  }
  pass('真实 DOCX 与 FlateDecode PDF 免手填保守提取 + 冲突/TBD 核对告警 + 结项六类落盘存档 + ZIP 导出 + 跨项目待核复用闭环通过。');
}

async function run(browser) {
  assert.notEqual(host.origin, member.origin);
  const [a, b] = await Promise.all([login(browser, host), login(browser, member)]);
  assert.notEqual(a.context(), b.context());
  await b.locator('#firstProject').waitFor();
  await a.locator('#captureText').waitFor();
  pass('Chrome 双独立上下文经一次性桌面凭据登录。');
  await layout(a, 1440);
  await dashboard(a);
  await evolution(a);
  const dark = await inspect(a);
  await themes(a, dark);
  await layout(a, 390);
  await layout(a, 1440);
  await team(a, b);
  await softBugs(a);
  await planAndIndependentVerify(a, b);
  await docIngestAndArchive(b);
}

(async () => {
  const browser = await chromium.launch({
    channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--no-proxy-server',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'],
  });
  try {
    console.log('Chrome ' + browser.version() + ' · Node ' + process.version + ' · 界面 v3');
    await run(browser);
  } finally {
    await browser.close();
  }
  pass('双方无控制台错误、未捕获异常或工作台以外的请求。');
})().catch((error) => {
  const detail = [error.message, ...failures].join(' / ').replace(/AW12@\S+|https?:\/\/\S+/g, '[隔离入口]')
    .replace(/[\w-]{30,}/g, '[标识]').slice(0, 740);
  console.error('FAIL', stage, error.name, detail);
  process.exitCode = 1;
});
