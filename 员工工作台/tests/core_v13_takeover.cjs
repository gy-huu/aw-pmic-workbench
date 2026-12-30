'use strict';
// Launch with core_v13_takeover.py. No mock routes, refresh buttons or API-driven user actions.
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const config = JSON.parse(fs.readFileSync(0, 'utf8'));
const failures = [];
let stage = '登录隔离工作台';
const domains = ['circuit', 'layout', 'architecture', 'verification'];
const rule = { title: 'VREF 接口规范', body: 'VREF 稳态 1.20 V，镜像支路总宽 4 µm。' };
const draft = { title: '私人偏置随手记', body: '尚未核实的个人猜想 PRIVATE-DRAFT-2937' };
const reason = '前仿已完成，申请接手镜像支路版图。';
const sketch = { title: '镜像管双指布局推演', summary: '保持总宽 4 µm，分成两指，核对栅线对称性。' };
const change = { name: 'MMN1 单指宽度', before: '4', after: '2', unit: 'µm', why: '双指等宽匹配' };
const criteria = '核对双指宽度均为 2 µm，补充正式版图与几何检查记录。';
const check = { name: '双指几何核对', detail: '合成版图两指各 2 µm，总宽 4 µm。未执行 DRC 或 LVS。' };
const delivery = '按电路 V2 更新两指布局，已复核几何尺寸。';
const click = (p, action, key) => p.locator('[data-do="' + action + '"]' +
  (key ? '[data-key="' + key + '"]' : '')).first().click();
const panel = (p, name) => p.locator('#panel[open] #panelForm [name="' + name + '"]');
const confirm = (p) => p.locator('#confirmAction').click();
const review = (p, action) => p.locator('#reviewPage [data-review="' + action + '"]').click();
const see = (p, selector, text) => p.locator(selector).filter({ hasText: text }).first().waitFor();
const file = (name, mimeType, data) => ({ name, mimeType, buffer: Buffer.from(data) });
const post = (r, action) => r.method() === 'POST' && new URL(r.url()).pathname === '/api/core' &&
  r.postDataJSON().action === action;
const csv = (peak) => 'time [us],VOUT [V]\n0,0\n1,' + peak + '\n2,1.20\n';
const schematic = (n) => ({
  bbox: [0, 0, 100, 60], unit: '图面单位',
  instances: [{ id: 'MMN1', name: 'MMN1', master: 'NMOS', bbox: [30, 13, 70, 47],
    params: { w: n === 1 ? '4u' : '2u', l: '0.5u', nf: n },
    pins: [{ name: 'G', net: 'VREF', x: 30, y: 30 }, { name: 'D', net: 'VOUT', x: 55, y: 47 },
      { name: 'S', net: 'VSS', x: 55, y: 13 }],
    shapes: [[[30, 30], [44, 30]], [[44, 19], [44, 41]], [[48, 19], [48, 41]],
      [[55, 47], [55, 40], [48, 40]], [[55, 13], [55, 20], [48, 20]]]
      .map((points, i) => ({ id: 's' + i, type: 'line', layer: 'symbol', points })),
  }],
});
const layout = (prefix, gap) => ({
  bbox: [0, 0, 10, 6],
  shapes: [5 - gap / 2 - 0.5, 5 + gap / 2].map((x, i) => ({
    id: prefix + '-' + i, type: 'rect', layer: 'POLY', purpose: 'drawing', net: 'VREF',
    bbox: [x, 2, x + 0.5, 4],
  })),
});

async function context(browser, cfg) {
  assert.match(cfg.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert(![18743, 18745, 8743].includes(Number(new URL(cfg.origin).port)));
  const ctx = await browser.newContext({
    acceptDownloads: true, viewport: { width: 1550, height: 1000 }, locale: 'zh-CN', serviceWorkers: 'block',
  });
  await ctx.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.origin === cfg.origin) return route.continue();
    failures.push('页面请求越出本机工作台');
    return route.abort();
  });
  const p = await ctx.newPage();
  p.setDefaultTimeout(6500);
  p.on('dialog', (dlg) => dlg.accept());
  p.on('pageerror', (e) => failures.push(e.name));
  p.on('response', (r) => {
    if (r.status() >= 400 && r.url().includes('/api/')) failures.push('HTTP ' + r.status());
  });
  p.on('request', (r) => {
    if (r.method() !== 'POST' || new URL(r.url()).pathname !== '/api/core') return;
    const { action, shared } = r.postDataJSON();
    if (shared || ['shareCard', 'shareMaterial', 'collabSync', 'createDemand'].includes(action))
      failures.push('意外的手动共享或同步 ' + action);
  });
  await p.goto(cfg.origin + '/entry#' + cfg.ticket, { waitUntil: 'commit' });
  await p.waitForURL(cfg.origin + '/');
  await p.locator('#firstProject').waitFor();
  return p;
}

// Arm the receiving DOM first. Use Chrome's POST start time, excluding Playwright's click auto-wait.
// All expected elements must be visible together, including both attachments on a co-sync.
async function timed(from, to, action, expected, submit) {
  const observer = await to.evaluateHandle((expected) => {
    const shown = () => expected.every(([selector, text]) =>
      [...document.querySelectorAll(selector)].some((el) => el.checkVisibility() && el.textContent.includes(text)));
    if (shown()) throw Error('动作发出前对端已显示结果');
    return { end: new Promise((resolve) => {
      const watch = new MutationObserver(() => {
        if (shown()) finish(performance.timeOrigin + performance.now());
      });
      const finish = (time) => { watch.disconnect(); clearTimeout(timer); resolve(time); };
      const timer = setTimeout(() => finish(null), 6500);
      watch.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true });
    }) };
  }, expected);
  const [end, response] = await Promise.all([
    observer.evaluate((v) => v.end),
    from.waitForResponse((r) => post(r.request(), action)),
    submit(),
  ]);
  await observer.dispose();
  assert(response.ok() && end, '对端未自动收到 ' + action);
  const req = response.request(), data = req.postDataJSON();
  const start = req.timing().startTime;
  const ms = end - start;
  assert(start > 0 && ms >= 0, 'Chrome 请求计时无效');
  const label = data.op ? action + ' ' + data.op : action;
  console.log('跨窗口 ' + label + ' → 对端 DOM ' + ms.toFixed(1) + ' ms');
  if (action === 'collabJoin') assert(ms < 500, '接手申请提醒超过 500 ms');
  return data;
}

// Observe only the application's own completed responses. A quiet long poll is not a team event.
function watchPeer(a, b) {
  const checks = [];
  let localOnly = false, sawBundle = false, sawCoSync = false;
  a.on('request', (req) => {
    if (post(req, 'collabCoSync')) localOnly = false;
  });
  b.on('requestfinished', (req) => {
    const url = new URL(req.url());
    if (url.pathname !== '/api/core' || url.searchParams.get('read') === 'export') return;
    const quiet = localOnly;
    checks.push((async () => {
      const res = await req.response();
      if (res.status() === 204) return;
      const body = await res.json();
      const raw = JSON.stringify(body);
      if (Object.values(draft).some((s) => raw.includes(s))) failures.push('收到李工的私有稿');
      const seq = body.collab?.lastSeq;
      if (seq === 6 && body.cards.length === 1 && body.cards[0].id === rule.id) sawBundle = true;
      if (seq === 7) failures.push('电路 V2 与需求单分批到达');
      if (seq === 8 && body.collab.demands[0]?.proposalSketch?.title === sketch.title) sawCoSync = true;
      if (quiet && (body.changed || (body.collab && seq !== 6) ||
          raw.includes(sketch.title) || raw.includes('电路 V2'))) failures.push('推演期间收到协同事件或未发布材料');
    })().catch(() => failures.push('无法核对钱工侧响应')));
  });
  return {
    begin() { localOnly = true; },
    async verify() {
      await Promise.all(checks);
      assert.deepEqual(failures, []);
      assert(sawBundle && sawCoSync && !localOnly, '缺少自动打包或联合同步的对端快照');
    },
  };
}

async function attachments(p, views, peak) {
  const data = { schema: 'aw.design.geometry.v1', unit: 'µm', ...views };
  await panel(p, 'geometryFile').setInputFiles(file('design.json', 'application/json', JSON.stringify(data)));
  if (peak) await panel(p, 'waveFile').setInputFiles(file('vout.csv', 'text/csv', csv(peak)));
}

async function wave(p, peak) {
  await p.locator('.cr-wave canvas').waitFor();
  await see(p, '.cr-wave .cr-hash', createHash('sha256').update(csv(peak)).digest('hex'));
  await see(p, '.cr-wave [data-review=max]', peak + ' V');
  await see(p, '.cr-sample[title^="VOUT · V"]', 't = 0.000001 s　' + peak + ' V');
}

async function inspectTransistor(p, n) {
  await p.locator('[data-dv-action=schematic]').click();
  await p.locator('.dv-canvas').waitFor();
  await p.locator('.dv-items [data-dv-action=locate]').filter({ hasText: 'MMN1' }).click();
  await see(p, '[data-dv-parameter=w]', n === 1 ? '4u' : '2u');
  await see(p, '[data-dv-parameter=nf]', String(n));
}

async function inspectLayout(p, prefix) {
  await p.locator('[data-dv-action=layout]').click();
  await p.locator('.dv-canvas').waitFor();
  const fingers = p.locator('.dv-items [data-dv-action=locate]');
  assert.equal(await fingers.count(), 2);
  await fingers.first().click();
  for (const label of [prefix + '-0', 'POLY', 'VREF']) await see(p, '.dv-params', label);
}

async function addCard(a, card, active) {
  await click(a, 'newCard');
  await panel(a, 'title').fill(card.title);
  await panel(a, 'body').fill(card.body);
  await panel(a, 'kind').selectOption(active ? 'rule' : 'note');
  if (active) await panel(a, 'active').check();
  assert.equal(await panel(a, 'active').isChecked(), active);
  assert.equal(await panel(a, 'shared').count(), 0);
  await confirm(a);
  const tile = a.locator('#tiles [data-card]').filter({ hasText: card.title });
  await tile.waitFor();
  assert.match(await tile.innerText(), active ? /K001.*现行/s : /K002.*待核/s);
  card.id = await tile.getAttribute('data-card');
}

async function cache(a, count) {
  await see(a, '#validationCache', count + ' 份摘要已保留');
  assert.equal(await a.locator('#validationCache > .tight').innerText(), '没有可清理的孤立缓存。');
  assert(await a.locator('[data-do=cleanupOrphans]').isDisabled());
}

// A2 already has an official drawing. Exercise the zero-item branch separately before V1.
async function sandboxOnly(a) {
  await click(a, 'nav', 'review');
  await click(a, 'newSandbox');
  await panel(a, 'domain').selectOption('layout');
  await panel(a, 'subject').fill('仅有沙盒');
  await panel(a, 'title').fill('独立缓存预览');
  await panel(a, 'summary').fill('核对沙盒独占的波形引用。');
  await panel(a, 'waveFile').setInputFiles(file('solo.csv', 'text/csv', csv(1.38)));
  await confirm(a);
  await see(a, '.cr-header', '本机联合推演沙盒（未外发）');
  await wave(a, 1.38);
  await review(a, 'close');
  await see(a, '.sandbox-tile', '独立缓存预览');
  assert.equal(await a.locator('.tile[data-review]').count(), 0);
  await cache(a, 1);
  // Positive control: only removing this disposable draft should expose that one orphan.
  await click(a, 'delSandbox');
  await see(a, '#validationCache', '1 份未引用的摘要');
  await click(a, 'cleanupOrphans');
  await cache(a, 0);
  console.log('PASS 零正式材料时沙盒 CSV 被引用，删除临时稿后才出现 1 份孤立摘要，已清理。');
}

async function approve(p, title, major, { online, checked = false }) {
  await panel(p, 'attested').check();
  await confirm(p);
  await see(p, '.cr-header', '候选 V' + major);
  assert.equal(await p.locator('.cr-title').innerText(), title);
  if (checked) await see(p, '.cr-checks', check.detail);
  await p.locator('.cr-note').fill('已核对' + title + '合成材料，限本次交接演示。');
  await p.locator('.cr-consent').check();
  if (!checked) await p.locator('.cr-ack').check();
  assert.equal(await p.locator('.cr-share').count(), online ? 1 : 0);
  if (online) assert(!(await p.locator('.cr-share').isChecked()));
  await review(p, 'approve');
  const tile = p.locator('.tile[data-review]').filter({ hasText: title });
  await tile.filter({ hasText: '当前接收版' }).waitFor();
  assert.equal(await tile.locator('[data-do=teamPublish]').count(), online ? 1 : 0);
  return tile.getAttribute('data-review');
}

async function circuit(a, v1) {
  const n = v1 ? 2 : 1;
  if (v1) {
    await click(a, 'reviewOpen', v1);
    await review(a, 'revise');
    assert.equal(await panel(a, 'domain').inputValue(), 'circuit');
    await click(a, 'addRow', 'changes');
    for (const [name, value] of Object.entries(change)) await panel(a, name).fill(value);
  } else {
    await click(a, 'newReview');
    await panel(a, 'subject').fill('电路');
    assert.equal(await panel(a, 'domain').count(), 0);
  }
  const title = '电路 V' + n;
  await panel(a, 'title').fill(title);
  await panel(a, 'summary').fill('镜像支路前仿，单指宽度 ' + (4 / n) + ' µm，合成测试数据。');
  await attachments(a, { schematic: schematic(n) }, v1 ? 1.26 : 1.45);
  return approve(a, title, n, { online: !!v1 });
}

async function inspectCircuit(b, id, n) {
  await click(b, 'reviewOpen', id);
  await see(b, '.cr-header', '来自 电路·李工 的交接版 V' + n + '（只读审阅）');
  assert.equal(await b.locator('[data-review=approve],[data-review=revise],[data-review=restore]').count(), 0);
  await inspectTransistor(b, n);
  await wave(b, n === 1 ? 1.45 : 1.26);
  if (n === 2) {
    const diff = await b.locator('.cr-diff').innerText();
    for (const label of ['MMN1 · W', '4u', '2u', '1.45', '1.26']) assert(diff.includes(label), label);
  }
  await review(b, 'close');
  await b.locator('.team-room').waitFor();
}

async function takeover(a, b, v1) {
  stage = '主机默认四域、一次性配对码';
  await click(a, 'nav', 'team');
  await click(a, 'teamHost');
  await panel(a, 'name').fill('李工');
  assert.equal(await panel(a, 'ip').inputValue(), '127.0.0.1');
  assert.equal(await panel(a, 'port').inputValue(), '0');
  assert.deepEqual(await a.locator('#panelForm').evaluate((f) => new FormData(f).getAll('domains')), domains);
  await confirm(a);
  await see(a, '.team-room', '空缺　无');
  await see(a, '#content', '暂无团队留版');
  await see(a, '#content', '暂无共享知识卡');
  await click(a, 'teamInvite');
  const code = await a.locator('#teamCode').inputValue();
  const invite = /^AW12@127\.0\.0\.1:(\d+)\/R-[a-f0-9]{32}\/[a-f0-9]{32}$/.exec(code);
  assert(invite && ![18743, 18745, 8743].includes(Number(invite[1])), '配对地址不符合隔离要求');
  await click(a, 'close');
  assert(!(await a.locator('#teamCode').inputValue()));
  await click(a, 'nav', 'home');

  stage = '零空缺，钱工申请接手版图';
  await b.locator('#teamBadge').click();
  await click(b, 'teamJoin');
  await panel(b, 'code').fill(code);
  await confirm(b);
  await panel(b, 'name').fill('钱工');
  assert.equal(await panel(b, 'domains').count(), 0);
  const occupied = await panel(b, 'requestDomains').evaluateAll((boxes) =>
    boxes.map((box) => [box.value, box.checked, box.labels[0].textContent]));
  assert.deepEqual(occupied.map(([key]) => key).sort(), [...domains].sort());
  assert(occupied.every(([, checked, label]) => !checked && label.includes('当前由 李工 托管')));
  await b.getByLabel('版图设计 · 当前由 李工 托管').check();
  await panel(b, 'note').fill(reason);
  await timed(b, a, 'collabJoin', [
    ['#toast', '钱工 申请接手 版图 模块'], ['[data-do=teamTakeoverFocus]', '钱工 申请接手版图设计'],
  ], () => confirm(b));
  await see(b, '.team-room', '序号 3');
  await see(b, '.team-seat', '已接入 · 待接手职责域');
  await see(b, '#content', '暂无共享知识卡');
  await see(b, '#content', '暂无团队留版');
  await click(a, 'teamTakeoverFocus');
  await see(a, '.team-takeover', reason);

  stage = 'A1 批准并自动交接 K001 与电路 V1';
  const incoming = '.lineage [data-do=reviewOpen][data-key="' + v1 + '"]';
  await timed(a, b, 'collabTakeoverDecide', [
    ['[data-do=card][data-key="' + rule.id + '"]', 'K001 · ' + rule.title],
    [incoming, '电路 · V1'], ['.team-seat p', '版图设计'], ['.team-room', '序号 6'],
  ], () => a.getByRole('button', { name: '同意移交并自动打包交接' }).click());
  await see(a, '#toast', '自动打包共享 1 张现行卡、1 份基线图纸');
  for (const p of [a, b]) {
    await see(p, '#teamBadge', '在线 2 人');
    const seat = (name) => p.locator('.team-seat').filter({ hasText: name }).locator('p');
    assert.equal(await seat('钱工').innerText(), '版图设计');
    assert.equal(await seat('李工').innerText(), '电路设计 · 系统与架构 · 验证与测试');
  }
  await a.locator('[data-do=teamTakeoverReq][data-key=layout]').waitFor();
  assert.equal(await b.locator('[data-do=teamTakeoverReq][data-key=layout]').count(), 0);
  assert.equal(await b.locator('#content [data-do=card]').count(), 1);
  await click(b, 'card', rule.id);
  await see(b, '#panelForm', rule.body);
  await see(b, '#panelForm', '共享 · 来自 电路·李工');
  assert.equal(await b.locator('#panelForm [data-do=edit]').count(), 0);
  await click(b, 'close');
  await inspectCircuit(b, v1, 1);
  console.log('PASS 四域满席申请，版图席位移交钱工，自动交接 K001 与电路 V1 原理图和前仿波形。');
}

async function coSync(a, b, v1, peer) {
  stage = 'A2 版图本机沙盒与电路 V2 独立留版';
  await see(b, '.team-room', '序号 6');
  peer.begin();
  await click(a, 'nav', 'review');
  // Once transferred, layout is available for local exploration only.
  await click(a, 'newReview');
  assert.deepEqual(await panel(a, 'domain').evaluate((s) => [...s.options].map((o) => o.value)),
    domains.filter((d) => d !== 'layout'));
  await click(a, 'close');
  await a.getByRole('button', { name: '＋ 本机跨模块沙盒' }).click();
  await panel(a, 'domain').selectOption('layout');
  await panel(a, 'subject').fill('版图');
  await panel(a, 'title').fill(sketch.title);
  await panel(a, 'summary').fill(sketch.summary);
  await click(a, 'addRow', 'changes');
  for (const [name, value] of Object.entries(change)) await panel(a, name).fill(value);
  await attachments(a, { schematic: schematic(2), layout: layout('SKETCH', 1) }, 1.31);
  await confirm(a);
  await see(a, '.cr-header', '本机联合推演沙盒（未外发）');
  await inspectLayout(a, 'SKETCH');
  await wave(a, 1.31);
  await review(a, 'close');
  await cache(a, 2);
  const tile = a.locator('.sandbox-tile').filter({ hasText: sketch.title });
  const id = await tile.getAttribute('data-sandbox');
  assert.match(id, /^S-[a-f0-9]{32}$/);
  const v2 = await circuit(a, v1);
  assert.notEqual(v1, v2);
  await cache(a, 3);
  assert.equal(await b.locator('.team-demand,.sandbox-tile,[data-key="' + v2 + '"]').count(), 0);
  await see(b, '.team-room', '序号 6');
  await see(b, '.lineage [data-do=reviewOpen]', '电路 · V1');
  await tile.getByRole('button', { name: '定稿并同步给负责人 →' }).click();
  assert.equal(await panel(a, 'fromDomain').inputValue(), 'circuit');
  assert.equal(await panel(a, 'toDomain').inputValue(), 'layout');
  assert.equal(await panel(a, 'sandboxId').inputValue(), id);
  assert.equal(await panel(a, 'title').inputValue(), sketch.title);
  assert.equal(await panel(a, 'body').inputValue(), sketch.summary);
  assert.deepEqual(await panel(a, 'materialId').evaluate((s) => [...s.options].map((o) => o.value)), ['', v2]);
  await see(a, '#panelForm [name=materialId]', '电路 V2 · 尚未共享');
  await panel(a, 'materialId').selectOption(v2);
  await panel(a, 'acceptance').fill(criteria);
  stage = 'A2 联合同步 V2、需求与推演示意';
  const key = '[data-do=reviewOpen][data-key="' + v2 + '"]';
  const sent = await timed(a, b, 'collabCoSync', [
    ['.lineage ' + key, '电路 · V2'], ['.team-demand ' + key, '关联定稿 · 电路 V2'],
    ['.team-demand [data-do=teamSketch]', sketch.title], ['.team-demand', '待接单'],
  ], () => confirm(a));
  assert.equal(sent.materialId, v2);
  assert.equal(sent.sandboxId, id);
  await see(b, '.team-criteria', criteria);
  await see(a, '.team-demand', '待接单');
  await peer.verify();
  console.log('PASS 李工跨域推演与电路 V2 留版期间，钱工侧协同序号保持 6，沙盒波形无孤立缓存。');
  await inspectCircuit(b, v2, 2);
  return id;
}

async function inspectSketch(b, id) {
  stage = '钱工只读查看随单示意的四视图、推演参数及波形';
  await click(b, 'teamSketch');
  await see(b, '.cr-header', '来自 电路·李工 的随单推演示意（仅供参考，非正式版）');
  await see(b, '.cr-facts', id);
  await see(b, '.cr-decision', '不会覆盖你的正式图纸');
  assert.deepEqual(await b.locator('.cr-header button').allTextContents(), ['返回']);
  assert.equal(await b.locator('.cr-note,.cr-demandForm,[data-review=approve],[data-review=revise]').count(), 0);
  assert.deepEqual(await b.locator('.cr-changes tbody td').allTextContents(), Object.values(change));
  await inspectTransistor(b, 2);
  await b.locator('[data-dv-action=pinmap]').click();
  await see(b, '.dv-pinmap', 'VREF');
  await b.locator('[data-dv-action=topology]').click();
  await b.locator('.dv-topology [data-dv-action=junction][data-dv-port=G]').first().click();
  await see(b, '.dv-pinInfo', '引脚 G');
  await inspectLayout(b, 'SKETCH');
  await wave(b, 1.31);
  await review(b, 'close');
}

async function deliver(a, b, id) {
  await inspectSketch(b, id);
  stage = '接单、采纳示意与正式版图 V1';
  await timed(b, a, 'demand', [['.team-demand', '修改中']], () => b.locator('[data-op=accept]').click());
  await see(b, '.team-demand', '修改中');
  await b.getByRole('button', { name: '采纳示意建本域候选' }).click();
  await see(b, '#panelForm', '示意附件不会自动成为正式材料');
  assert.deepEqual(await panel(b, 'domain').evaluate((s) => [...s.options].map((o) => o.value)), ['layout']);
  assert.equal(await panel(b, 'subject').inputValue(), '版图');
  assert.equal(await panel(b, 'title').inputValue(), sketch.title);
  assert.equal(await panel(b, 'summary').inputValue(), sketch.summary);
  for (const [key, value] of Object.entries(change)) assert.equal(await panel(b, key).inputValue(), value);
  assert.equal(await panel(b, 'keepDrawings').count(), 0);
  await panel(b, 'title').fill('版图 V1');
  await panel(b, 'summary').fill('根据电路 V2 复核两指几何，图纸由版图负责人重新提交。');
  await attachments(b, { layout: layout('FINAL', 1.5) });
  await click(b, 'addRow', 'checks');
  const row = b.locator('[data-row=checks]');
  await row.locator('[name=name]').fill(check.name);
  await row.locator('[name=status]').selectOption('passed');
  await row.locator('[name=detail]').fill(check.detail);
  const v1 = await approve(b, '版图 V1', 1, { online: true, checked: true });
  assert.equal(await b.locator('.sandbox-tile').count(), 0);
  await click(b, 'nav', 'team');
  await b.getByRole('button', { name: '绑定新版交接' }).click();
  await see(b, '#panelForm', '版图 · V1 · 将同步给团队');
  assert.equal(await panel(b, 'materialId').inputValue(), v1);
  await panel(b, 'note').fill(delivery);
  stage = '绑定交接与李工图内回验';
  await timed(b, a, 'demand', [
    ['.team-demand', '待回验'], ['.lineage [data-key="' + v1 + '"]', '版图 · V1'],
  ], () => confirm(b));
  await click(a, 'teamResult');
  await see(a, '.cr-header', '来自 版图·钱工 的交接版 V1（只读审阅）');
  await see(a, '.cr-facts', v1);
  await inspectLayout(a, 'FINAL');
  assert.equal(await a.locator('.cr-wave').count(), 0);
  assert.deepEqual(await a.locator('.cr-changes tbody td').allTextContents(), Object.values(change));
  await see(a, '.cr-checkRow', check.detail);
  await see(a, '.cr-verification', criteria);
  await see(a, '.cr-verification', delivery);
  await timed(a, b, 'demand', [['.team-demand', '已闭环']], () => review(a, 'verify'));
  for (const p of [a, b]) {
    await see(p, '.team-demand', '已闭环');
    await see(p, '.team-room', '序号 12');
  }
  console.log('PASS V2 关联需求、只读示意四视图与波形、接单采纳、正式版图 V1 独立交接及图内回验。');
}

async function download(p, name) {
  const [zip] = await Promise.all([p.waitForEvent('download'), click(p, 'export')]);
  assert.match(zip.suggestedFilename(), /\.zip$/i);
  await zip.saveAs(path.join(config.out, name + '.zip'));
}

async function run(browser) {
  const a = await context(browser, config.circuit);
  const b = await context(browser, config.layout);
  assert.notEqual(a.context(), b.context());
  const peer = watchPeer(a, b);
  stage = '李工建立单机项目与现行、待核两张知识卡';
  await a.locator('#firstProject [name=name]').fill('镜像支路 · 联合设计');
  await a.locator('#firstProject [name=goal]').fill('核对双指几何与前仿波形。');
  await a.locator('#firstProject button').click();
  await a.locator('#captureText').waitFor();
  await click(a, 'nav', 'memory');
  await addCard(a, rule, true);
  await addCard(a, draft, false);
  stage = '零正式材料项目的沙盒波形预览';
  await sandboxOnly(a);
  stage = '李工单机前仿 V1 未共享留版';
  const v1 = await circuit(a);
  await takeover(a, b, v1);
  const sandbox = await coSync(a, b, v1, peer);
  await deliver(a, b, sandbox);
  stage = '下载双方交接包';
  await download(a, 'circuit');
  await download(b, 'layout');
  await peer.verify();
}

(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
  try {
    console.log('Chrome ' + browser.version() + ' · Node ' + process.version + ' · V1.3 双独立 BrowserContext');
    await run(browser);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  const detail = String(e.message || '').replace(/AW12@\S+/g, '[配对码]').replace(/[a-zA-Z0-9_-]{30,}/g, '[标识]')
    .replace(/http\S+/g, '[本机入口]').slice(0, 450);
  console.error('FAIL', stage, e.name, detail, failures.join(', '));
  process.exitCode = 1;
});
