'use strict';
// Run only through core_v12_collab.py. Entry tickets and the single-use code never enter argv or logs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const config = JSON.parse(fs.readFileSync(0, 'utf8'));
const failures = [];
let stage = '本机登录';
const click = (p, action, key) => p.locator('[data-do="' + action + '"]' +
  (key ? '[data-key="' + key + '"]' : '')).first().click();
const panel = (p, name) => p.locator('#panel[open] #panelForm [name="' + name + '"]').first();
const confirm = (p) => p.locator('#confirmAction').click();
const review = (p, key) => p.locator('[data-review="' + key + '"]').first().click();
const onScreen = (p, text, scope = 'body') => p.locator(scope).filter({ hasText: text }).first().waitFor();
const warnsOnExit = (p) => p.evaluate(() => !window.dispatchEvent(new Event('beforeunload', { cancelable: true })));
const shot = async (p, name) => {
  if (process.env.AW_V12_SHOTS) await p.screenshot({ path: path.join(process.env.AW_V12_SHOTS, name + '.png') });
};
const title = '减小镜像支路单指宽度';
const criteria = '核对 MMN1 单指 2 µm，过冲不超过 1.30 V。';
const requirement = '版图需要对称匹配，保持总宽不变，将器件拆成两指。';
const geometry = (v) => ({
  schema: 'aw.design.geometry.v1', unit: 'µm',
  schematic: { bbox: [0, 0, 100, 60], unit: '图面单位',
    instances: [{ id: 'MMN1', name: 'MMN1', master: 'NMOS', bbox: [30, 13, 70, 47],
      params: { w: v === 1 ? '4u' : '2u', l: '0.5u', nf: v },
      pins: [{ name: 'G', net: 'VREF', x: 30, y: 30 }, { name: 'D', net: 'OUT', x: 55, y: 47 },
        { name: 'S', net: 'VSS', x: 55, y: 13 }],
      shapes: [[[30, 30], [44, 30]], [[44, 19], [44, 41]], [[48, 19], [48, 41]],
        [[55, 47], [55, 40], [48, 40]], [[55, 13], [55, 20], [48, 20]]]
        .map((points, k) => ({ id: 's' + k, type: 'line', layer: 'symbol', points })),
    }] },
  layout: { bbox: [0, 0, 60, 40], shapes: [
    { type: 'rect', id: 'M1-01', net: 'VREF', layer: 'M1', purpose: 'drawing', bbox: [6, 9, 48, 21] },
  ] },
});
async function context(browser, cfg) {
  assert.match(cfg.origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  assert(![18745, 18743].includes(Number(new URL(cfg.origin).port)));
  const ctx = await browser.newContext({ acceptDownloads: true, viewport: { width: 1550, height: 1000 }, locale: 'zh-CN' });
  await ctx.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.protocol === 'blob:' || url.origin === cfg.origin) return route.continue();
    failures.push('外部请求');
    return route.abort();
  });
  const p = await ctx.newPage();
  p.setDefaultTimeout(6500);
  p.on('dialog', (dlg) => dlg.accept());
  p.on('pageerror', (e) => failures.push(e.name));
  p.on('response', (r) => {
    if (r.status() >= 400 && r.url().includes('/api/')) failures.push('HTTP ' + r.status());
  });
  await p.goto(cfg.origin + '/entry#' + cfg.ticket, { waitUntil: 'commit' });
  await p.waitForURL(cfg.origin + '/');
  await p.locator('#firstProject').waitFor();
  return p;
}
async function checkRoomWatch(p) {
  const waitUrl = (url) => url.pathname === '/api/core' && url.searchParams.get('read') === 'collabWait';
  const nextWait = () => p.waitForRequest((r) => waitUrl(new URL(r.url())));
  const hidden = (value) => p.evaluate((hide) => {
    if (hide) Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    else delete document.hidden;
    document.dispatchEvent(new Event('visibilitychange'));
  }, value);
  const expectAbort = async (request, action) => {
    const [failed] = await Promise.all([p.waitForEvent('requestfailed', (r) => r === request), action()]);
    assert.equal(failed.failure().errorText, 'net::ERR_ABORTED');
  };
  // Cover both the 30 ms rearm and the 750 ms error recovery window.
  const quiet = () => assert.rejects(p.waitForRequest((r) =>
    ['state', 'collabWait'].includes(new URL(r.url()).searchParams.get('read')), { timeout: 900 }), { name: 'TimeoutError' });
  await hidden(true);
  const [visible] = await Promise.all([nextWait(), hidden(false)]);
  await expectAbort(visible, () => hidden(true));
  await quiet();

  // Pause also wakes the server. Keep the request pending so only the browser can cancel it.
  let held = 0;
  await p.route(waitUrl, () => { held++; });
  const [active] = await Promise.all([nextWait(), hidden(false)]);
  await expectAbort(active, () => click(p, 'teamPause'));
  await onScreen(p, '恢复同步', '[data-do=teamSync]');
  await quiet();
  assert.equal(held, 1, '暂停后不应再发起长轮询');
  await p.unroute(waitUrl);
  assert.equal(await p.locator('body.offline').count(), 0);
  await Promise.all([nextWait(), click(p, 'teamSync')]);
  await p.locator('[data-do=teamPause]').waitFor();
}
async function checkTransferredReview(p) {
  // Exercise alternate rosters without adding seat changes to the two desktops' event log.
  const cases = await p.evaluate(() => {
    const me = { memberId: 'a', domains: ['layout'] }, other = { memberId: 'b', domains: ['circuit'] };
    const material = { id: 'M1', origin: 'local', ownerId: 'a', domain: 'circuit', shared: true,
      state: 'approved', major: 1, rev: 1, sha: 'a'.repeat(64), parameters: { w: '4u' } };
    const delivery = { fromMemberId: 'a', fromDomain: 'layout', resolvedMaterial: { id: 'M1' }, state: 'delivered' };
    function inspect(members, changes = {}, ticket = null) {
      const collab = { enabled: true, memberId: 'a', members, domains: { layout: '版图', circuit: '电路' } };
      const team = CoreCollab({ state: () => ({ collab }) });
      const d = { ...material, ...changes };
      const actions = team.reviewActions(d, ticket);
      const host = document.createElement('div');
      const view = CoreReview.open(host, d, { ...actions, revise() {}, restore() {}, decide() {}, continueWith() {} });
      const find = (selector) => host.querySelector(selector);
      find('[data-review=changeItem]')?.click();
      const result = {
        readOnly: actions.readOnly && !actions.canShare && find('.cr-header').textContent.includes('非本机当前职责域（只读审阅）'),
        edit: !!find('[data-review=revise],[data-review=restore],[data-review=approve],[data-review=return],[data-review=continue]'),
        ask: !!find('.cr-demandForm .cr-anchorRow') && !!find('[data-review=sendDemand]'),
        verify: !!find('[data-review=verify]'),
        notice: find('.cr-rail .cr-decision').textContent.includes('材料仅供只读查阅。'),
      };
      view.destroy();
      return result;
    }
    return {
      transferred: inspect([me, other], {}, delivery),
      vacant: inspect([me], {}, delivery),
      released: inspect([other], {}, delivery),
      private: inspect([me, other], { shared: false }),
      proposed: inspect([me, other], { state: 'proposed' }),
    };
  });
  const notice = { readOnly: true, edit: false, ask: false, verify: false, notice: true };
  assert.deepEqual(cases.transferred, { ...notice, ask: true, verify: true, notice: false });
  assert.deepEqual(cases.vacant, { ...notice, verify: true });
  for (const key of ['released', 'private', 'proposed']) assert.deepEqual(cases[key], notice, key);
}
async function checkRequesterHandoff(p) {
  const cases = await p.evaluate(() => {
    const host = { memberId: 'a', domains: ['architecture'], isHost: true };
    const target = { memberId: 'c', domains: ['circuit'] };
    const hostTarget = { ...target, isHost: true };
    const successor = { memberId: 'd', domains: ['layout'] };
    const vacant = [host, target], held = [...vacant, successor];
    const base = { fromMemberId: 'b', fromDomain: 'layout', toDomain: 'circuit', comments: [], anchors: [] };
    const delivered = { ...base, id: 'review', state: 'delivered', resolvedMaterial: { id: 'M1' } };
    const clarify = { ...base, id: 'info', state: 'clarify' };
    function inspect(me, members) {
      const collab = { enabled: true, memberId: me.memberId, isHost: !!me.isHost, members, conflicts: [],
        domains: { architecture: '架构', circuit: '电路', layout: '版图' }, demands: [delivered, clarify] };
      const blank = () => '';
      const team = CoreCollab({
        state: () => ({ collab, cards: [] }), reviews: () => [], h: String, heading: blank, tag: blank,
        empty: blank, smallDate: blank,
        btn: (action, label, key, css, extra) => action === 'teamCommand' ? `<button ${extra}></button>` : '',
      });
      const root = document.createElement('div');
      root.innerHTML = team.page();
      const has = (id, op) => !!root.querySelector(`[data-demand="${id}"] [data-op="${op}"]`);
      const result = { id: 'M1', domain: 'circuit', ownerId: target.memberId, state: 'approved', major: 1,
        origin: me.memberId === target.memberId ? 'local' : 'peer' };
      const drawing = document.createElement('div');
      const view = CoreReview.open(drawing, result, team.reviewActions(result, delivered));
      const reviewVerify = !!drawing.querySelector('[data-review=verify]');
      view.destroy();
      return {
        pending: team.pending(collab).map((d) => d.id),
        attention: team.attention(collab).map((item) => item[2]),
        verify: has('review', 'verify'), reopen: has('review', 'reopen'), supplement: has('info', 'supplement'), reviewVerify,
      };
    }
    return { successor: inspect(successor, held), hostHeld: inspect(host, held),
      hostVacant: inspect(host, vacant), nonHostVacant: inspect(target, vacant),
      hostOnly: inspect(hostTarget, [hostTarget]) };
  });
  const allowed = { pending: ['review', 'info'], attention: ['待我回验', '待我补充'],
    verify: true, reopen: true, supplement: true, reviewVerify: true };
  const denied = { pending: [], attention: [], verify: false, reopen: false, supplement: false, reviewVerify: false };
  for (const key of ['successor', 'hostVacant', 'hostOnly']) assert.deepEqual(cases[key], allowed, key);
  for (const key of ['hostHeld', 'nonHostVacant']) assert.deepEqual(cases[key], denied, key);
}
async function checkDeliveryPicker(p) {
  const cases = await p.evaluate(async () => {
    const prior = { id: 'old-v1', ownerId: 'b', domain: 'circuit', subject: '原图', subjectKey: 'old',
      state: 'approved', isCurrent: true, major: 1 };
    const first = { ...prior, id: 'new-v1', ownerId: 'd', subject: '接手图纸', subjectKey: 'new' };
    const next = { ...prior, id: 'old-v2', major: 2 };
    const unrelated = { ...next, id: 'other-v2', subject: '其他图纸', subjectKey: 'other' };
    async function pick(memberId, items, resolvedMaterial) {
      const d = { id: 'request', state: 'accepted', toDomain: 'circuit',
        targetMaterial: { id: prior.id, major: 1 }, resolvedMaterial };
      const collab = { enabled: true, memberId, members: [{ memberId, domains: ['circuit', 'layout'] }], demands: [d] };
      const form = document.createElement('form');
      const team = CoreCollab({ state: () => ({ collab }), reviews: () => items, h: String,
        option: (id, label) => new Option(label, id).outerHTML, field: () => '', note: () => '',
        modal: (title, html) => { form.innerHTML = html; } });
      try {
        await team.action('teamCommand', d.id, { dataset: { op: 'deliver' } });
      } catch (e) {
        return e.message;
      }
      return [...form.elements.materialId.options].map((o) => o.value);
    }
    const excluded = [prior, { ...first, id: 'stale', isCurrent: false }, { ...first, id: 'layout', domain: 'layout' },
      { ...first, id: 'peer', origin: 'peer' }];
    return {
      successor: await pick('d', [...excluded, first]),
      noSuccessorVersion: await pick('d', excluded),
      original: await pick('b', [{ ...prior, isCurrent: false }, unrelated, next]),
      noNewVersion: await pick('b', [prior, unrelated]),
      unknownOwner: await pick('d', [{ ...prior, ownerId: '' }, first]),
      afterReopen: await pick('d', [prior, first], { id: first.id, major: 1 }),
    };
  });
  assert.deepEqual(cases.successor, ['new-v1']);
  assert.equal(cases.noSuccessorVersion, '请先在工程审阅中批准本职责域的新版材料。');
  assert.deepEqual(cases.original, ['old-v2']);
  assert.equal(cases.noNewVersion, '请先在工程审阅中批准同一对象的新版材料。');
  assert.equal(cases.unknownOwner, cases.noNewVersion);
  assert.equal(cases.afterReopen, cases.noNewVersion);
}
async function checkLateReplies(p, state, refresh) {
  stage = 'V1.3 迟到的弹窗、协同和项目回执';
  const room = state.collab, [run] = state.runs;
  await p.evaluate(() => {
    const original = window.fetch;
    window.held = new Map();
    window.fetch = async (resource, init) => {
      const response = await original(resource, init);
      const key = init?.body ? JSON.parse(init.body).action : new URL(resource, location.href).searchParams.get('read');
      if (held.get(key) === true) await new Promise((release) => held.set(key, release));
      return response;
    };
  });
  const hold = async (key, trigger) => {
    await p.evaluate((k) => { held.set(k, true); }, key);
    await trigger();
    await p.waitForFunction((k) => typeof held.get(k) === 'function', key);
    return () => p.evaluate((k) => {
      held.get(k)();
      held.delete(k);
      return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }, key);
  };
  for (const [page, operation, control] of [
    ['memory', 'previous', 'previous'], ['runs', 'run', 'run'], ['review', 'review', 'reviewOpen'],
    ['team', 'collabSync', 'teamSync'], ['team', 'collabInvite', 'teamInvite'], ['team', 'collabAddresses', 'teamHost'],
  ]) {
    if (operation === 'collabAddresses') {
      state.collab = { domains: room.domains, enabled: false };
      await refresh();
    }
    await click(p, 'nav', page);
    const release = await hold(operation, () => click(p, control));
    await click(p, 'project');
    await panel(p, 'name').fill('保留这个编辑器');
    await release();
    assert.equal(await panel(p, 'name').inputValue(), '保留这个编辑器', operation);
    await click(p, 'close');
  }
  state.collab = room;
  state.coreOnly = true;
  await refresh();
  await p.evaluate(() => {
    const set = window.setTimeout, clear = window.clearTimeout;
    const live = new Set();
    window.setTimeout = (fn, ms, ...args) => {
      const timer = set(fn, ms, ...args);
      if (ms === 600000) live.add(timer);
      return timer;
    };
    window.clearTimeout = (timer) => { live.delete(timer); clear(timer); };
    window.inviteTimers = () => live.size;
    window.restoreTimers = () => { window.setTimeout = set; window.clearTimeout = clear; };
  });
  await click(p, 'teamInvite');
  await p.locator('#teamCode').waitFor();
  assert.equal(await p.evaluate(() => inviteTimers()), 1);
  await p.keyboard.press('Escape');
  assert.equal(await p.locator('#teamCode').inputValue(), '');
  assert.equal(await p.evaluate(() => inviteTimers()), 0);
  await p.evaluate(() => restoreTimers());
  const second = { ...state.project, id: 'P-second', name: '另一个项目' };
  state.projects.push(second);
  Object.assign(run.steps[0], { state: 'asking', rev: 5, pendingChoice: {
    question: '选择输入', options: [{ id: 'a', label: '甲' }, { id: 'b', label: '乙' }],
  } });
  await click(p, 'nav', 'home');
  await click(p, 'newFlow');
  await click(p, 'nav', 'home');
  await refresh();
  assert(!await warnsOnExit(p));
  await click(p, 'run', run.id);
  await p.locator('#panel .choice-card input').last().check();
  await panel(p, 'customText').fill('从工作卡带回');
  await p.keyboard.press('Escape');
  assert(await p.locator('#choiceSpot input').last().isChecked());
  assert.equal(await p.locator('#choiceSpot textarea').inputValue(), '从工作卡带回');
  await p.locator('#choiceSpot textarea').fill('');
  assert(await warnsOnExit(p), 'radio-only answers are drafts too');
  const answer = await hold('answerChoice', () => click(p, 'answerChoice'));
  const changed = await hold('state', () => p.selectOption('#project', second.id));
  await answer();
  assert(await p.locator('#shell').evaluate((s) => s.inert), 'late answer must not restart the old project');
  await changed();
  await p.waitForFunction((key) => document.querySelector('#project').value === key, second.id);
  assert.equal(await p.locator('#choiceSpot input:checked').count(), 0);
  assert(!await warnsOnExit(p));
  const pending = await hold('reviews', () => click(p, 'refresh'));
  await click(p, 'shutdown');
  await onScreen(p, '服务正在退出', '#alert');
  await pending();
  assert.equal(await p.locator('#sync').textContent(), '未连接');
  assert(await p.locator('body.offline').count());
  console.log('PASS V1.3 迟到请求保留新编辑器，拍板草稿同步且不会逆转项目切换，关停后保持离线。');

  stage = 'V1.3 锁定期间重新登录与断网';
  const lock = p.locator('[data-aw-lock]');
  await p.evaluate(() => localStorage.setItem('aw-desk.access.v1', 'isolated-first'));
  await p.route('**/api/lock', async (route) => {
    await p.evaluate(() => localStorage.setItem('aw-desk.access.v1', 'isolated-next'));
    await route.fulfill({ json: { ok: true } });
  }, { times: 1 });
  await Promise.all([p.waitForResponse('**/api/lock'), lock.click()]);
  await p.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert(await p.evaluate(() => localStorage.getItem('aw-desk.access.v1') === 'isolated-next'));
  assert.equal(new URL(p.url()).pathname, '/');
  await p.route('**/api/lock', (route) => route.abort('failed'), { times: 1 });
  await Promise.all([p.waitForURL(config.circuit.origin + '/entry'), lock.click()]);
  assert(await p.evaluate(() => !localStorage.getItem('aw-desk.access.v1')));
  console.log('PASS V1.3 配对码定时器随对话框销毁，迟到锁定保留新会话，离线锁定清除旧会话。');
}

// Drive the actual UI in its own page. No V1.3 API call may enter the V1.2 event logs.
async function checkV13(browser) {
  const p = await browser.newPage({ locale: 'zh-CN' });
  p.setDefaultTimeout(4500);
  p.on('dialog', (dlg) => dlg.accept());
  p.on('pageerror', (e) => failures.push(e.message));
  const domains = { circuit: '电路设计', layout: '版图设计', architecture: '系统与架构', verification: '验证与测试' };
  const project = { id: 'P-test', name: '联合推演', goal: '核对版图匹配', rev: 1 };
  const result = { kind: 'result', version: 2, text: '局部匹配推演' };
  const step = { id: 'W-1', worker: 'rd_floorplan', state: 'done', history: [result],
    resultHash: 'e'.repeat(64), coreRefs: [], context: '' };
  const run = { id: 'R-1', flow: 'design', state: 'done', done: 2, task: '版图推演任务', reasons: [],
    steps: [step, { ...step, id: 'W-2', worker: 'knowledge' }] };
  const state = { project, projects: [project], roles: [], runs: [run], cards: [], collab: { enabled: false, domains } };
  const host = { memberId: 'a', name: '李工', domains: Object.keys(domains), isHost: true, online: true };
  const peer = { memberId: 'b', name: '钱工', domains: [], online: true };
  const waiting = { memberId: 'c', name: '周工', domains: [], online: false };
  const takeover = { id: 'TKO-1', domain: 'layout', fromMemberId: 'b', fromName: peer.name, ownerName: host.name,
    ownerMemberId: 'a', note: '负责共心布局', state: 'pending' };
  const room = { enabled: true, memberId: 'b', domains, members: [host, peer, waiting], online: true, conflicts: [],
    takeovers: [takeover], demands: [], ip: '127.0.0.1', port: 0, lastSeq: 1 };
  const source = { id: 'D-1', subject: '电路', major: 2, rev: 3, sha: 'a'.repeat(64) };
  const target = { id: 'D-2', subject: '版图 Straße', major: 1, rev: 1, sha: 'b'.repeat(64) };
  const local = { ...source, ownerId: 'a', domain: 'circuit', state: 'approved', isCurrent: true, origin: 'local',
    changes: [], checks: [], feedback: [], title: '电路定稿' };
  const other = { ...local, ...target, ownerId: 'b', domain: 'layout', origin: 'peer', shared: true, title: '版图定稿' };
  const items = [local, other, { ...local, id: 'old', isCurrent: false }, { ...local, id: 'draft', state: 'proposed' },
    { ...local, id: 'third-party', origin: 'peer' }, { ...other, id: 'private', shared: false }];
  const writes = [], reads = [], extraDrafts = [];
  const parameters = { '间距': '1.2 µm', '偏移': 0 };
  let sandbox, sketch, candidate;
  const replies = {
    collabAddresses: () => ({ addresses: ['127.0.0.1'] }),
    collabInvite: () => ({ code: 'isolated', expiresIn: 600 }),
    collabSync: () => ({}),
    shareCard: () => ({}),
    retire: () => ({}),
    saveModelRouting: () => ({}),
    answerChoice: () => ({}),
    demand: () => ({}),
    shutdown: () => ({}),
    collabInspect: ({ code }) => code === 'mixed'
      ? { name: '空缺与接手', domains: ['layout'], occupied: { circuit: host.name } }
      : { name: '同事项目', domains: [], occupied: Object.fromEntries(host.domains.map((k) => [k, host.name])) },
    collabJoin: ({ code }) => { if (code !== 'mixed') state.collab = room; },
    collabSeat: ({ memberId }) => { room.members = room.members.filter((m) => m.memberId !== memberId); },
    collabTakeoverRequest: () => ({}),
    collabTakeoverDecide: () => {
      host.domains = ['circuit', 'architecture'];
      peer.domains = ['layout', 'verification'];
      Object.assign(takeover, { state: 'approved', bundledCards: 2, bundledMaterials: 1 });
      return takeover;
    },
    wave: () => ({ wave: { count: 2, t: [0, 1], series: [{ name: 'OUT', values: [0, 1] }] },
      receipt: { releasedBytes: 12, id: 'wave-1' } }),
    stageSandbox: ({ proposal }) => {
      sandbox = { ...proposal, id: 'S-1', rev: (proposal.rev || 0) + 1, sha: (proposal.id ? 'd' : 'c').repeat(64), state: 'sandbox' };
      if (!proposal.id) Object.assign(sandbox, { parameters, note: '保留本机说明',
        checks: [{ name: '布局验证', status: 'unverified', detail: '待核' }],
        basisSha: '1'.repeat(64), baseHash: '2'.repeat(64) });
      return { id: sandbox.id, rev: sandbox.rev };
    },
    stage: ({ proposal }) => {
      candidate = { ...proposal, id: 'D-candidate', rev: (proposal.rev || 0) + 1, sha: 'f'.repeat(64),
        state: 'proposed', origin: 'local', ownerId: room.memberId, isCurrent: false, feedback: [] };
      return { id: candidate.id, rev: candidate.rev };
    },
    collabCoSync: () => ({}),
    deleteSandbox: () => { sandbox = null; },
  };
  await p.route('**/*', (route) => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== config.circuit.origin) {
      failures.push('隔离页面外部请求');
      return route.abort();
    }
    if (request.method() === 'GET' && !url.pathname.startsWith('/api/')) return route.continue();
    const read = url.searchParams.get('read'), id = url.searchParams.get('id');
    let result;
    if (request.method() === 'POST') {
      const { projectId, requestId, ...payload } = request.postDataJSON();
      writes.push(payload);
      if (replies[payload.action]) result = replies[payload.action](payload) || { ok: true };
    } else if (read === 'state') result = { ...state,
      project: state.projects.find((v) => v.id === url.searchParams.get('project')) || state.project };
    else if (read === 'previous') result = { jobs: [] };
    else if (read === 'run' && id === run.id) result = run;
    else if (read === 'history') result = { history: [state.cards.find((c) => c.id === id)], impact: [], affected: [] };
    else if (read === 'reviews') {
      const { geometry, ...summary } = sandbox || {};
      result = { items: candidate ? [...items, candidate] : items, scratch: {},
        sandboxes: sandbox ? [{ ...summary, hasGeometry: !!geometry }, ...extraDrafts] : [] };
    } else if (read === 'review' && id === sandbox?.id) result = sandbox;
    else if (read === 'review') result = id === candidate?.id ? candidate : items.find((m) => m.id === id);
    else if (read === 'demandSketch') {
      reads.push(Object.fromEntries(url.searchParams));
      result = sketch;
    }
    if (!result) {
      failures.push('未预期的隔离请求 ' + (read || writes.at(-1)?.action));
      return route.abort();
    }
    return route.fulfill({ json: result, headers: { 'X-AW-Token': 'isolated' } });
  });
  const formValues = (name) => panel(p, name).evaluate((field) => [...field.options].map((o) => o.value));
  const refresh = async () => {
    await click(p, 'refresh');
    await p.locator('[data-do=refresh][data-busy]').waitFor({ state: 'detached' });
  };
  let pulseId = 0;
  const pulse = async () => {
    state.enabled = true;
    state.model = 'isolated-' + ++pulseId;
    await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await p.waitForFunction((label) => document.querySelector('#model').textContent === label, state.model);
  };
  try {
    stage = 'V1.3 全域默认与满席配对';
    await p.goto(config.circuit.origin + '/');
    await fits(p, 320);
    const drawer = p.locator('#workspaceMenu'), toggle = p.locator('[data-do=menu]');
    for (const dismiss of [
      () => p.keyboard.press('Escape'), () => p.mouse.click(312, 120),
      () => drawer.locator('[data-do=closeMenu]').click(), () => click(p, 'nav', 'home'),
      () => fits(p, 1550),
    ]) {
      await toggle.click();
      assert(await drawer.isVisible());
      assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
      await dismiss();
      assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
      if (p.viewportSize().width === 320) assert(!await drawer.isVisible());
    }
    await click(p, 'nav', 'team');
    await click(p, 'teamHost');
    assert.deepEqual(await p.locator('#panelForm').evaluate((f) => new FormData(f).getAll('domains')), Object.keys(domains));
    await onScreen(p, '默认启用全功能工作台', '#panelForm');
    await panel(p, 'domains').uncheck();
    assert(await warnsOnExit(p), 'checkbox-only changes must be guarded');
    await click(p, 'close');
    await click(p, 'teamJoin');
    await panel(p, 'code').fill('mixed');
    await confirm(p);
    await panel(p, 'name').fill(peer.name);
    await p.locator('[name=domains][value=layout]').check();
    await p.locator('[name=requestDomains][value=circuit]').check();
    await confirm(p);
    await onScreen(p, '已加入', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'collabJoin', code: 'mixed', name: peer.name,
      domains: ['layout'], requestDomains: ['circuit'], note: '' });
    await click(p, 'teamJoin');
    await panel(p, 'code').fill('isolated');
    await confirm(p);
    await panel(p, 'name').fill(peer.name);
    assert.deepEqual(await p.locator('#panelForm').evaluate((f) =>
      [...f.querySelectorAll('[type=checkbox]')].map((el) => [el.name, el.value, el.checked])),
    Object.keys(domains).map((k) => ['requestDomains', k, false]));
    await onScreen(p, '版图设计 · 当前由 李工 托管', '#panelForm');
    await confirm(p);
    await onScreen(p, '请至少认领一个空缺职责域，或勾选要申请接手的模块。', '#panelError');
    await p.locator('[name=requestDomains][value=layout]').check();
    await panel(p, 'note').fill(takeover.note);
    await confirm(p);
    await onScreen(p, '已接入 · 待接手职责域', '.team-seat');
    assert.deepEqual(writes.at(-1), { action: 'collabJoin', code: 'isolated', name: peer.name,
      domains: [], requestDomains: ['layout'], note: takeover.note });
    assert.equal(await p.locator('[data-do=teamSeat]').count(), 0, '非主机不能调整或移除成员');
    assert(await p.locator('[data-do=teamCoSync]').isDisabled());
    assert.equal(await p.locator('[data-do=teamTakeoverReq][data-key=layout],[data-do=teamTakeoverDecide]').count(), 0);
    await click(p, 'teamTakeoverReq', 'verification');
    await confirm(p);
    await onScreen(p, '已提交接手申请', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'collabTakeoverRequest', domain: 'verification', note: '' });
    stage = 'V1.3 接手申请待办与移交';
    await click(p, 'nav', 'home');
    Object.assign(room, { memberId: 'a', isHost: true });
    const card = { id: 'K-1', code: 'K001', title: '版图匹配', kind: 'rule', rev: 1, state: 'active',
      shared: true, domain: 'layout', body: '镜像管需对称', tags: [], refs: [], stale: true, staleReasons: ['待复查'] };
    state.cards = [card, { ...card, id: 'K-2', code: 'K002', domain: 'circuit' },
      { ...card, id: 'K-3', code: 'K003', shared: false }];
    await refresh();
    await onScreen(p, '钱工 申请接手 版图 模块', '#toast');
    assert.equal(await p.locator('[data-key=team] .sideCount').textContent(), '1');
    assert.equal(await p.locator('[data-card="K-1"] [data-do=edit]').count(), 1);
    await click(p, 'teamTakeoverFocus', takeover.id);
    await onScreen(p, '模块接手申请', '.team-takeovers');
    assert.deepEqual(await p.locator('[data-takeover]').evaluate((tile) =>
      [...tile.querySelectorAll('[data-decision]')].map((b) => [b.dataset.decision, b.textContent])),
    [['approve', '同意移交并自动打包交接'], ['decline', '暂不移交']]);
    await p.locator('[data-decision=approve]').click();
    await onScreen(p, '已移交模块，自动打包共享 2 张现行卡、1 份基线图纸。', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'collabTakeoverDecide', id: takeover.id, decision: 'approve', note: '' });
    assert.equal(await p.locator('[data-key=team] .sideCount').count(), 0);
    stage = 'V1.3 主机移除无职责域成员';
    const remove = p.locator('.team-seat [data-do=teamSeat][data-op=remove]');
    assert.equal(await remove.count(), 1);
    assert.equal(await remove.getAttribute('data-key'), waiting.memberId);
    assert.equal(await remove.getAttribute('data-domain'), '');
    await p.locator('.team-seat').filter({ hasText: waiting.name }).locator('summary').click();
    await onScreen(p, '移除成员', '[data-op=remove]');
    const [dialog] = await Promise.all([p.waitForEvent('dialog'), remove.click()]);
    assert.equal(dialog.message(), '移除当前无职责席位的成员周工？');
    await onScreen(p, '已移除成员', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'collabSeat', op: 'remove', memberId: waiting.memberId, domain: '' });
    assert.equal(await remove.count(), 0);
    stage = 'V1.3 移交后原作者仅能查看本域外共享卡';
    await click(p, 'nav', 'memory');
    assert.deepEqual(await p.locator('[data-card] [data-do=edit]').evaluateAll((buttons) =>
      buttons.map((b) => b.dataset.key)), ['K-2', 'K-3']);
    for (const [id, count] of [['K-1', 0], ['K-2', 2], ['K-3', 2]]) {
      await click(p, 'card', id);
      await onScreen(p, card.body, '#panelForm');
      assert.equal(await p.locator('#panelForm [data-do=edit],#panelForm [data-do=retire]').count(), count, id);
      await click(p, 'close');
    }
    // The list still shows an edit button, but the detail request now returns a shared card.
    state.cards[2].shared = true;
    await click(p, 'edit', 'K-3');
    await onScreen(p, '完整修订记录', '#panelForm');
    assert.equal(await p.locator('#panelForm [data-do=edit],#panelForm [data-do=retire],#confirmAction').count(), 0);
    await click(p, 'close');
    stage = 'V1.3 卡片详情与撤回确认均绑定展示版本';
    const own = state.cards[2];
    Object.assign(own, { shared: false, stale: false });
    await refresh();
    await click(p, 'card', own.id);
    await p.locator('[data-do=teamCard]').waitFor();
    const beforePin = writes.length;
    own.rev++;
    await pulse();
    for (const action of ['teamCard', 'retire']) {
      await click(p, action);
      await onScreen(p, '知识卡版本或归属已变化', '#panelError');
    }
    await click(p, 'close');
    await click(p, 'card', own.id);
    await click(p, 'retire');
    await panel(p, 'reason').fill('版本失效');
    own.rev++;
    await pulse();
    await confirm(p);
    await onScreen(p, '知识卡版本或归属已变化', '#panelError');
    assert.equal(writes.length, beforePin);
    await click(p, 'close');
    await click(p, 'card', own.id);
    await click(p, 'teamCard');
    await onScreen(p, '已加入团队共享', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'shareCard', id: own.id, rev: own.rev });
    await click(p, 'card', own.id);
    await click(p, 'retire');
    await panel(p, 'reason').fill('版本失效');
    await confirm(p);
    await onScreen(p, '已撤回', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'retire', id: own.id, rev: own.rev, reason: '版本失效' });
    state.cards = [];
    console.log('PASS V1.3 全域默认、满席申请、审批交接、主机移除无席位成员与共享卡权限。');

    stage = 'V1.3 沙盒新建、四视图与修订';
    await click(p, 'nav', 'review');
    await click(p, 'newSandbox');
    assert.deepEqual(await formValues('domain'), Object.keys(domains));
    await click(p, 'close');
    await click(p, 'nav', 'runs');
    await click(p, 'run', run.id);
    assert(await p.locator('.task-block').first().evaluate((block) => {
      const css = getComputedStyle(block);
      return css.paddingLeft === '13px' && css.paddingRight === '13px' && css.borderTop === css.borderBottom;
    }));
    await p.locator('[data-step="W-1"] > summary').click();
    await click(p, 'jobSandbox', step.id);
    assert.equal(await panel(p, 'domain').inputValue(), 'layout');
    assert.equal(await panel(p, 'summary').inputValue(), result.text);
    await panel(p, 'subject').fill('版图推演');
    await panel(p, 'title').fill('镜像管对称布局');
    await panel(p, 'summary').fill('按 ABBA 布置');
    await click(p, 'addRow', 'changes');
    await click(p, 'delRow');
    await click(p, 'addRow', 'changes');
    const change = { name: 'nf', before: '1', after: '2', unit: '指', why: '匹配' };
    for (const [k, v] of Object.entries(change)) await panel(p, k).fill(v);
    await panel(p, 'geometryFile').setInputFiles({ name: 'view.json', mimeType: 'application/json',
      buffer: Buffer.from(JSON.stringify(geometry(2))) });
    await panel(p, 'waveFile').setInputFiles({ name: 'out.csv', mimeType: 'text/csv', buffer: Buffer.from('time,OUT\n0,0\n1,1') });
    await confirm(p);
    await onScreen(p, '本机联合推演沙盒（未外发）', '.cr-header');
    assert.equal(writes.at(-1).action, 'stageSandbox');
    for (const k of ['id', 'rev', 'sha', 'parameters']) assert(!Object.hasOwn(writes.at(-1).proposal, k), k);
    assert.deepEqual(sandbox.changes, [change]);
    assert.equal(sandbox.domain, 'layout');
    assert.equal(sandbox.sourceJob, step.id);
    assert.equal(sandbox.sourceRev, result.version);
    assert.equal(sandbox.geometry.wave.count, 2);
    await p.locator('.dv-canvas').waitFor();
    const actions = () => p.locator('.cr-header').evaluate((h) =>
      [...h.querySelectorAll('button')].map((b) => [b.dataset.review, b.textContent]));
    assert.deepEqual(await actions(), [['coSync', '定稿并同步给负责人'], ['revise', '修改沙盒推演'], ['close', '返回']]);
    const initial = sandbox;
    await review(p, 'revise');
    await panel(p, 'summary').fill('按 ABBA 布置，核对走线等长');
    await confirm(p);
    await onScreen(p, '按 ABBA 布置，核对走线等长', '.cr-summary');
    const edited = writes.at(-1).proposal;
    assert.deepEqual([edited.id, edited.rev, edited.sha], [initial.id, initial.rev, initial.sha]);
    assert.deepEqual(edited.parameters, parameters);
    for (const field of ['checks', 'note', 'basisSha', 'baseHash']) assert.deepEqual(edited[field], initial[field], field);
    assert.deepEqual(sandbox.parameters, parameters);
    assert.deepEqual(sandbox.geometry.layout, geometry(2).layout);
    await review(p, 'coSync');
    assert.equal(await panel(p, 'sandboxId').inputValue(), sandbox.id);
    await click(p, 'close');
    await review(p, 'close');
    await onScreen(p, '本机沙盒 · 版图设计', '.sandbox-tile');
    await click(p, 'editSandbox', sandbox.id);
    assert.equal(await panel(p, 'after').inputValue(), '2');
    await click(p, 'close');
    await fits(p, 390);
    stage = 'V1.3 无发起席位、目标空缺或初始同步中不显示沙盒同步';
    for (const [reason, overrides] of [
      ['单机', { enabled: false }],
      ['无发起席位', { memberId: waiting.memberId, isHost: false, members: [host, peer, waiting] }],
      ['版图席位空缺', { members: [host, { ...peer, domains: ['verification'] }] }],
      ['本机负责版图', { memberId: peer.memberId, isHost: false }],
      ['初始同步中', { catchingUp: true }],
    ]) {
      state.collab = { ...room, ...overrides };
      await refresh();
      await onScreen(p, sandbox.title, '.sandbox-tile');
      assert.equal(await p.locator('.sandbox-tile [data-do=teamCoSync]').count(), 0, reason);
      await click(p, 'reviewOpen', sandbox.id);
      await onScreen(p, '本机联合推演沙盒', '.cr-header');
      assert.equal(await p.locator('[data-review=coSync]').count(), 0, reason);
      await review(p, 'close');
    }
    state.collab = room;
    const alternate = { ...sandbox, id: 'S-2', title: '第二份推演稿', summary: '第二份方案' };
    extraDrafts.push(alternate);
    await refresh();
    await click(p, 'teamCoSync', sandbox.id);
    stage = 'V1.3 联合同步材料筛选与精确请求';
    await onScreen(p, '定稿并联合同步给负责人', '#panelForm');
    assert.deepEqual(await formValues('materialId'), ['', source.id]);
    await panel(p, 'fromDomain').selectOption('architecture');
    assert.deepEqual(await formValues('materialId'), ['']);
    await panel(p, 'fromDomain').selectOption('circuit');
    assert.deepEqual(await formValues('targetMaterial'), ['', target.id]);
    assert.equal(await panel(p, 'toDomain').inputValue(), 'layout');
    await panel(p, 'toDomain').selectOption('verification');
    assert.deepEqual(await formValues('sandboxId'), ['']);
    assert.deepEqual(await formValues('targetMaterial'), ['']);
    assert.equal(await panel(p, 'body').inputValue(), '');
    await panel(p, 'toDomain').selectOption('layout');
    assert.equal(await panel(p, 'sandboxId').inputValue(), sandbox.id);
    assert.equal(await panel(p, 'title').inputValue(), sandbox.title);
    assert.equal(await panel(p, 'body').inputValue(), sandbox.summary);
    for (const choice of ['', alternate.id, sandbox.id]) {
      await panel(p, 'sandboxId').selectOption(choice);
      await panel(p, 'toDomain').selectOption('verification');
      await panel(p, 'toDomain').selectOption('layout');
      const picked = [sandbox, alternate].find((s) => s.id === choice);
      assert.equal(await panel(p, 'sandboxId').inputValue(), choice, 'preserve explicit per-domain selection');
      assert.equal(await panel(p, 'title').inputValue(), picked?.title || '');
      assert.equal(await panel(p, 'body').inputValue(), picked?.summary || '');
    }
    extraDrafts.length = 0;
    await panel(p, 'materialId').selectOption(source.id);
    await panel(p, 'targetMaterial').selectOption(target.id);
    await panel(p, 'priority').selectOption('urgent');
    await panel(p, 'acceptance').fill(criteria);
    sandbox.rev++;
    await confirm(p);
    await onScreen(p, '沙盒稿已变化', '#panelError');
    assert(!writes.some((w) => w.action === 'collabCoSync'), '不能发出另一个窗口修改过的沙盒稿');
    sandbox.rev--;
    await confirm(p);
    await onScreen(p, '联合同步需求已记录', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'collabCoSync', materialId: source.id, sandboxId: sandbox.id,
      materialRev: source.rev, materialSha: source.sha, sandboxRev: sandbox.rev, sandboxSha: sandbox.sha,
      demand: { fromDomain: 'circuit', toDomain: 'layout', targetMaterial: target, priority: 'urgent',
        title: sandbox.title, body: sandbox.summary, acceptance: criteria } });
    await click(p, 'teamCoSync');
    for (const name of ['materialId', 'sandboxId', 'targetMaterial']) assert.equal(await panel(p, name).inputValue(), '');
    await panel(p, 'sandboxId').selectOption(sandbox.id);
    assert.equal(await panel(p, 'title').inputValue(), sandbox.title);
    assert.equal(await panel(p, 'body').inputValue(), sandbox.summary);
    await panel(p, 'sandboxId').selectOption('');
    await panel(p, 'title').fill(title);
    await panel(p, 'body').fill(requirement);
    await confirm(p);
    await p.locator('#panel').waitFor({ state: 'hidden' });
    const unbound = writes.at(-1);
    assert.equal(unbound.action, 'collabCoSync');
    assert.equal(unbound.materialId, '');
    assert.equal(unbound.sandboxId, '');
    for (const k of ['materialRev', 'materialSha', 'sandboxRev', 'sandboxSha']) assert(!Object.hasOwn(unbound, k), k);
    console.log('PASS V1.3 本机沙盒参数、图纸和波形、修订留存、四视图及联合同步请求。');

    stage = 'V1.3 随单示意只读、采纳和转研发';
    sketch = { ...sandbox, state: 'sketch', origin: 'peer', ownerName: host.name, sandbox: true };
    const demand = { id: 'DMD-1', code: '电路需求-001', fromDomain: 'circuit', fromName: host.name, fromMemberId: 'a',
      toDomain: 'layout', comments: [], anchors: [], state: 'accepted', title, body: requirement, acceptance: criteria,
      sourceMaterial: source, proposalSketch: { title: sketch.title, summary: sketch.summary, hasGeometry: true } };
    room.demands = [demand];
    Object.assign(room, { memberId: 'b', isHost: false });
    local.origin = 'peer';
    local.shared = true;
    other.origin = 'local';
    await click(p, 'refresh');
    await onScreen(p, '关联定稿 · 电路 V2', '[data-do=reviewOpen][data-key=D-1]');
    await onScreen(p, '查看随单推演示意稿 · ' + sketch.title, '[data-do=teamSketch]');
    await fits(p, 320);
    await fits(p, 1550);
    await click(p, 'teamSketch', demand.id);
    await onScreen(p, '来自 电路·李工 的随单推演示意（仅供参考，非正式版）', '.cr-header');
    await onScreen(p, '不会覆盖你的正式图纸', '.cr-rail .cr-decision');
    assert.deepEqual(await actions(), [['close', '返回']]);
    assert.equal(await p.locator('.cr-note,.cr-demandForm,[data-review=approve]').count(), 0);
    await review(p, 'close');
    await click(p, 'teamAdoptSketch', demand.id);
    assert.deepEqual(await formValues('domain'), ['layout']);
    assert.equal(await panel(p, 'title').inputValue(), sketch.title);
    assert.equal(await panel(p, 'summary').inputValue(), sketch.summary);
    assert.equal(await panel(p, 'after').inputValue(), change.after);
    assert.deepEqual(reads, Array(2).fill({ read: 'demandSketch', project: project.id, id: demand.id }));
    await click(p, 'close');
    await click(p, 'teamAI', demand.id);
    const spec = await p.locator('#flowForm').evaluate((f) => Object.fromEntries(new FormData(f)));
    assert(spec.task.includes('随单推演示意 · ' + sketch.title + '\n' + sketch.summary));
    assert.equal(spec.basis, [source.id, source.rev, source.sha, 'approved'].join('|'));
    assert.equal(spec.workers, 'layout');
    assert.equal(writes.at(-1).action, 'collabCoSync', '查看、采纳和转 AI 不应自动提报或执行');
    await click(p, 'nav', 'review');
    assert.equal(await p.locator('.sandbox-tile [data-do=teamCoSync]').count(), 0);
    const removed = sandbox;
    await click(p, 'delSandbox', sandbox.id);
    await onScreen(p, '已删除本机沙盒稿', '#toast');
    assert.deepEqual(writes.at(-1), { action: 'deleteSandbox', id: removed.id, rev: removed.rev, sha: removed.sha });
    assert.equal(await p.locator('.sandbox-tile').count(), 0);
    console.log('PASS V1.3 随单关联定稿、只读示意、采纳为本域候选预填、转 AI 与本地删除。');

    stage = 'V1.3 示意采纳按规范化对象名跟随 V1 → V2';
    // Python casefold maps Straße to strasse. Lowercasing the pinned display name alone would miss V2.
    other.subjectKey = '版图 strasse';
    const v2 = { ...other, id: 'D-3', subject: '版图 STRASSE', major: 2, rev: 2, sha: 'e'.repeat(64) };
    other.isCurrent = false;
    items.push(v2);
    await click(p, 'nav', 'team');
    await refresh();
    const originalSketch = sketch;
    sketch = { ...originalSketch, subject: target.subject, subjectKey: other.subjectKey };
    await click(p, 'teamAdoptSketch', demand.id);
    assert.equal(await panel(p, 'subject').inputValue(), v2.subject, '无目标时使用示意的规范化对象名');
    await click(p, 'close');

    demand.targetMaterial = target;
    sketch = { ...originalSketch, parameters: [{ name: '间距', value: 1.2, unit: 'µm' }] };
    await refresh();
    await click(p, 'teamAdoptSketch', demand.id);
    assert.equal(await panel(p, 'subject').inputValue(), v2.subject, '优先沿用目标图纸的现行版');
    assert(await panel(p, 'subject').evaluate((field) => field.readOnly));
    await onScreen(p, v2.sha.slice(0, 12), '#panelForm');
    await panel(p, 'attested').check();
    await confirm(p);
    await onScreen(p, '候选材料 r1 已提交', '#toast');
    const staged = writes.at(-1);
    assert.equal(staged.action, 'stage');
    assert.equal(staged.proposal.baseHash, v2.sha);
    assert.equal(staged.proposal.subject, v2.subject);
    assert.deepEqual(staged.proposal.parameters, sketch.parameters);
    assert.deepEqual(staged.proposal.changes, [change]);
    assert(!Object.hasOwn(staged.proposal, 'geometry'), '示意附件不能自动成为正式材料');
    await review(p, 'revise');
    await panel(p, 'attested').check();
    await confirm(p);
    await onScreen(p, '候选材料 r2 已提交', '#toast');
    assert.deepEqual(writes.at(-1).proposal.parameters, sketch.parameters, '常规修订保留已有顶层参数');
    await review(p, 'close');
    await click(p, 'nav', 'team');
    await click(p, 'teamAdoptSketch', demand.id);
    await onScreen(p, '已有候选 r2', '#toast');
    assert(!await p.locator('#panel').isVisible());
    console.log('PASS V1.3 规范化对象名、V1 → V2 基线摘要、常规修订保留参数与重复采纳拦截。');

    stage = 'V1.3 原需求定位与回验版本';
    Object.assign(room, { memberId: 'a', isHost: true });
    Object.assign(other, { origin: 'peer', geometry: sketch.geometry, parameters });
    v2.origin = 'peer';
    const delivered = { id: v2.id, rev: v2.rev, sha: v2.sha };
    Object.assign(demand, { state: 'delivered', resolvedMaterial: { ...delivered, subject: v2.subject, major: v2.major },
      anchors: [{ mode: 'wave', signal: 'OUT', time: 1, label: '波形定位' },
        { mode: 'parameters', parameter: '间距', label: '参数定位' }] });
    await refresh();
    for (const [index, target] of ['.cr-wave', '.cr-position'].entries()) {
      await p.locator('.team-anchor').nth(index).click();
      await p.locator(target).waitFor();
      assert(await p.locator(target).evaluate((node) => {
        const rect = node.getBoundingClientRect();
        return scrollY > 0 && rect.bottom > 0 && rect.top < innerHeight;
      }), target);
      await review(p, 'close');
    }
    const verify = p.locator('[data-review=verify]');
    await click(p, 'teamResult');
    assert(await verify.isEnabled());
    const original = demand.resolvedMaterial;
    demand.resolvedMaterial = { ...original, rev: original.rev + 1, sha: '9'.repeat(64) };
    await pulse();
    assert(await verify.isDisabled());
    await onScreen(p, '交接已变化', '.cr-verification');
    await review(p, 'close');
    demand.resolvedMaterial = original;
    await refresh();
    await click(p, 'teamResult');
    await review(p, 'verify');
    await onScreen(p, '回验通过', '#toast');
    const packet = { action: 'demand', id: demand.id, op: 'verify', verifiedMaterial: delivered };
    assert.deepEqual(writes.at(-1), packet);
    const count = writes.length;
    await p.locator('[data-op=verify]').click();
    await p.waitForFunction(() => !document.querySelector('[data-op=verify][data-busy]'));
    assert.equal(writes.length, count + 1);
    assert.deepEqual(writes.at(-1), packet);
    console.log('PASS V1.3 波形和参数定位、旧交接过期、列表与图内回验固定所见版本。');

    stage = 'V1.3 密钥状态与模型路由乐观锁';
    state.providers = { codex: { available: true } };
    state.modelPresets = { codex: ['default'], gemini: ['gemini-test'] };
    state.modelRouting = { global: { provider: 'codex', model: 'default', effort: 'low', tier: 'default' },
      centers: {}, departments: {}, workers: {} };
    for (const status of [{ source: 'env' }, { source: 'vault' }, { source: 'dpapi' },
      { source: 'none', vaultPresent: true }, { source: 'none', vaultCorrupt: true }]) {
      state.providers.gemini = status;
      await refresh();
      await click(p, 'modelRouting');
      assert.equal(await p.locator('#clearProviderKey').isEnabled(), status.source !== 'env');
      await click(p, 'close');
    }
    await click(p, 'modelRouting');
    const effort = p.locator('[data-level=global] [data-setting=effort]');
    await effort.selectOption('medium');
    state.modelRouting.global.effort = 'high';
    await pulse();
    await confirm(p);
    await onScreen(p, '模型路由已在其他窗口修改', '#panelError');
    assert.equal(await effort.inputValue(), 'medium');
    assert(!writes.some((w) => w.action === 'saveModelRouting'));
    await click(p, 'close');
    await click(p, 'modelRouting');
    await effort.selectOption('medium');
    await confirm(p);
    await onScreen(p, '已保存路由', '#toast');
    const saved = writes.at(-1);
    assert.equal(saved.action, 'saveModelRouting');
    assert.deepEqual(saved.expectedRouting, state.modelRouting);
    assert.equal(saved.routing.global.effort, 'medium');
    console.log('PASS V1.3 密钥库状态、路由并发冲突与完整初始快照。');
    await checkLateReplies(p, state, refresh);
  } finally {
    await p.close();
  }
}
async function drawing(a, v) {
  await click(a, 'nav', 'review');
  if (v === 1) {
    await click(a, 'newReview');
    await panel(a, 'subject').fill('带隙基准');
  } else {
    await click(a, 'reviewOpen');
    await review(a, 'revise');
  }
  assert.equal(await panel(a, 'domain').inputValue(), 'circuit');
  await panel(a, 'title').fill('电路 V' + v);
  await panel(a, 'summary').fill('比较镜像支路的单指宽度和过冲，合成材料 V' + v);
  await panel(a, 'geometryFile').setInputFiles({ name: 'drawing.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(geometry(v))) });
  await panel(a, 'waveFile').setInputFiles({ name: 'wave.csv', mimeType: 'text/csv',
    buffer: Buffer.from('time [us],VOUT [V]\n0,0\n1,' + (v === 1 ? '1.45' : '1.26') + '\n2,1.20\n') });
  await panel(a, 'attested').check();
  await confirm(a);
  await onScreen(a, '候选 V' + v, '.cr-header');
  await a.locator('.cr-note').fill('同版合成记录，仅作交接演示。');
  await a.locator('.cr-consent').check();
  await a.locator('.cr-ack').check();
  if (v === 1) await a.locator('.cr-share').check();
  else assert(!(await a.locator('.cr-share').isChecked()));
  await review(a, 'approve');
  await a.locator('.tile[data-review]').filter({ hasText: '电路 V' + v }).filter({ hasText: '当前接收版' }).waitFor();
}
async function download(p, name) {
  const pending = p.waitForEvent('download');
  await click(p, 'export');
  const result = await pending;
  await result.saveAs(path.join(config.out, name + '.zip'));
}
async function fits(p, width) {
  await p.setViewportSize({ width, height: 940 });
  await p.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), '页面溢出 ' + width);
}
async function timed(from, to, action, selector, match, submit) {
  // Observe the other DOM before the local POST, without a manual refresh or polling the API from tests.
  const visible = to.evaluate(([selector, match]) => new Promise((resolve, reject) => {
    const watch = new MutationObserver(() => {
      if (![...document.querySelectorAll(selector)].some((node) => node.textContent.includes(match))) return;
      watch.disconnect();
      clearTimeout(timer);
      resolve(Date.now());
    });
    const timer = setTimeout(() => { watch.disconnect(); reject(Error('对端没有自动刷新')); }, 8000);
    watch.observe(document.body, { childList: true, subtree: true, characterData: true });
  }), [selector, match]);
  const sent = from.waitForRequest((r) => r.method() === 'POST' && new URL(r.url()).pathname === '/api/core' &&
    r.postDataJSON().action === action).then(() => Date.now());
  const [end, start] = await Promise.all([visible, sent, submit()]);
  console.log('跨窗口 ' + action + ' → 对端 DOM ' + (end - start) + ' ms');
}
async function run(browser) {
  const a = await context(browser, config.circuit), b = await context(browser, config.layout);
  assert.notEqual(a.context(), b.context());
  stage = '建立电路主机';
  await a.locator('#firstProject [name=name]').fill('带隙基准 · 联合验证');
  await a.locator('#firstProject [name=goal]').fill('核对器件尺寸和输出过冲。');
  await a.locator('#firstProject button').click();
  await a.locator('#captureText').waitFor();
  await click(a, 'nav', 'team');
  await click(a, 'teamHost');
  await panel(a, 'name').fill('李工');
  assert.equal(await panel(a, 'ip').inputValue(), '127.0.0.1');
  assert.equal(await panel(a, 'port').inputValue(), '0');
  // Keep the V1.2 nine-event room circuit-only, leaving a vacant layout seat for 钱工.
  assert.equal(await a.locator('#panelForm [name=domains]:checked').count(), 4);
  for (const domain of ['layout', 'architecture', 'verification'])
    await a.locator('[name=domains][value=' + domain + ']').uncheck();
  assert.deepEqual(await a.locator('#panelForm').evaluate((f) => new FormData(f).getAll('domains')), ['circuit']);
  await confirm(a);
  await click(a, 'teamInvite');
  const code = await a.locator('#teamCode').inputValue();
  assert(code.startsWith('AW12@127.0.0.1:'));
  await click(a, 'close');
  assert(!(await a.locator('#teamCode').inputValue()));
  stage = '版图成员配对';
  await b.locator('#teamBadge').click();
  await click(b, 'teamJoin');
  await panel(b, 'code').fill(code);
  await confirm(b);
  await panel(b, 'name').fill('钱工');
  assert.equal(await b.locator('[name=domains][value=circuit]').count(), 0);
  await b.locator('[name=domains][value=layout]').check();
  await confirm(b);
  await onScreen(b, '在线 2 人', '#teamBadge');
  await onScreen(a, '钱工', '.team-room');
  console.log('PASS 电路李工、版图钱工两套独立工作台配对，已占职责域不可直接认领。');
  stage = '后台标签与暂停连接';
  await checkRoomWatch(b);
  console.log('PASS 隐藏和暂停均取消长轮询，无错误重试，恢复同步后重新监听。');
  stage = '原作者职责域转交与席位释放';
  await checkTransferredReview(a);
  console.log('PASS 本机旧版按当前席位只读，转交后可定位和回验，空缺、释放及未交接版显示说明。');
  stage = '发起职责域转交与主机代办';
  await checkRequesterHandoff(a);
  console.log('PASS 发起域接任人可回验、打回和补充，仅席位空缺时由主机代办。');
  stage = '交付职责域转交与版本筛选';
  await checkDeliveryPicker(a);
  console.log('PASS 接任人可交接新对象 V1，原负责人及打回后再次交付须选同一对象的更新版。');
  stage = '共享知识卡';
  await click(a, 'nav', 'memory');
  await click(a, 'newCard');
  await panel(a, 'title').fill('VREF 接口规范');
  await panel(a, 'body').fill('VREF 稳态 1.2 V。');
  await panel(a, 'kind').selectOption('rule');
  await panel(a, 'active').check();
  await panel(a, 'shared').check();
  await timed(a, b, 'capture', '#content', 'K001 · VREF 接口规范', () => confirm(a));
  await onScreen(b, 'K001 · VREF 接口规范', '#content');
  await onScreen(b, '在线 2 人', '#teamBadge');
  await onScreen(b, '共享 · 来自 电路·李工', '#content');
  stage = '作者查看和修订已共享的 K001';
  await a.locator('#tiles [data-card]').filter({ hasText: 'K001' }).locator('h3 [data-do=card]').click();
  await onScreen(a, 'K001 · VREF 接口规范', '#panelForm h2');
  await onScreen(a, '已共享', '#panelForm .cardline');
  assert.equal(await a.locator('#panelForm [data-do=teamCard]').count(), 0);
  await a.getByRole('button', { name: '修订或采纳', exact: true }).click();
  await onScreen(a, '已共享，修订或撤回会同步给团队。', '#panelForm');
  assert.equal(await panel(a, 'shared').count(), 0);
  await click(a, 'close');
  console.log('PASS 恢复后 K001 自动到达，作者详情和修订均显示共享状态，不再提供重复共享。');
  stage = '交接电路 V1';
  await timed(a, b, 'decide', '#content', '带隙基准 · V1', () => drawing(a, 1));
  await onScreen(b, '带隙基准 · V1', '#content');
  await click(a, 'nav', 'home');
  await click(b, 'reviewOpen');
  await onScreen(b, '来自 电路·李工 的交接版 V1（只读审阅）', '.cr-header');
  assert.equal(await b.locator('[data-review=approve],[data-review=return],[data-review=revise],[data-review=restore],[data-review=continue]').count(), 0);
  stage = '未提交的需求正文、回验条件和定位';
  const form = b.locator('.cr-demandForm');
  assert.equal(await warnsOnExit(b), false);
  for (const name of ['title', 'body', 'acceptance']) {
    const field = form.locator('[name=' + name + ']');
    await field.fill('  ');
    assert.equal(await warnsOnExit(b), false, name);
    await field.fill('未提交');
    assert.equal(await warnsOnExit(b), true, name);
    await field.fill('');
  }
  assert.equal(await warnsOnExit(b), false);
  stage = '点选器件、引脚、测距和波形';
  const canvas = b.locator('.dv-canvas');
  await b.locator('[data-dv-action=schematic]').click();
  const box = await canvas.boundingBox();
  await canvas.click({ position: { x: box.width * .565, y: box.height * .5 } });
  await shot(b, 'select');
  await b.locator('[data-dv-parameter=w]').first().click();
  await review(b, 'annotate');
  await onScreen(b, '参数 w', '.cr-anchors');
  assert.equal(await warnsOnExit(b), true, '仅有图纸定位时应提示未提交');
  await review(b, 'removeAnchor');
  assert.equal(await warnsOnExit(b), false, '删除最后一项定位后不应再提示');
  await review(b, 'annotate');
  await b.locator('[data-dv-action=topology]').click();
  await b.locator('[data-dv-action=junction][data-dv-port=G]').first().click();
  await review(b, 'annotate');
  await onScreen(b, '引脚 G', '.cr-anchors');
  await b.locator('[data-dv-action=layout]').click();
  await canvas.hover();
  await b.keyboard.press('m');
  await canvas.click({ position: { x: 110, y: 100 } });
  await canvas.click({ position: { x: 245, y: 160 } });
  await onScreen(b, '曼哈顿', '.dv-measure');
  await review(b, 'annotate');
  await b.keyboard.press('Escape');
  await review(b, 'max');
  await onScreen(b, '1.45', '.cr-anchors');
  await form.locator('[name=title]').fill(title);
  await form.locator('[name=body]').fill(requirement);
  await form.locator('[name=acceptance]').fill(criteria);
  await b.locator('[data-dv-action=schematic]').click();
  await shot(b, 'readonly');
  await timed(b, a, 'createDemand', '[data-do=teamFocus]', title, () => review(b, 'sendDemand'));
  await onScreen(a, title, '[data-do=teamFocus]');
  await onScreen(a, '1', '[data-key=team] .sideCount');
  await click(a, 'teamFocus');
  await onScreen(a, '版图需求-001', '.team-demand');
  await a.locator('.team-anchor').filter({ hasText: '参数 w' }).click();
  await a.locator('.dv-demandParameter[data-dv-parameter=w]').waitFor();
  await review(a, 'close');
  await a.locator('.team-anchor').filter({ hasText: '测距' }).click();
  await onScreen(a, '曼哈顿', '.dv-measure');
  await review(a, 'close');
  console.log('PASS K001 和 V1 自动到达，跨端只读、器件参数、连接表引脚、M 测距和过冲极值均已定位。');
  stage = '电路接单转派工';
  await a.locator('[data-op=accept]').click();
  await click(a, 'teamAI');
  const task = await a.locator('#flowForm [name=task]').inputValue();
  for (const item of [title, requirement, criteria, 'MMN1', '参数 w', '引脚 G', '1.45', '测距']) assert(task.includes(item));
  assert.equal(await a.locator('#flowForm [name=accept]').inputValue(), criteria);
  assert.match(await a.locator('#flowForm [name=basis]').inputValue(), /^D-[a-f0-9]{32}\|1\|[a-f0-9]{64}\|approved$/);
  await a.locator('#preview').click();
  await onScreen(a, 'MMN1', '#panelForm');
  await click(a, 'close');
  stage = '电路 V2 留版及绑定发布';
  await drawing(a, 2);
  await click(a, 'nav', 'team');
  await a.locator('[data-op=deliver]').click();
  await onScreen(a, '带隙基准 · V2 · 将同步给团队', '#panelForm');
  await panel(a, 'note').fill('已拆为两指，峰值 1.26 V。');
  await timed(a, b, 'demand', '.team-demand', '待回验', () => confirm(a));
  await onScreen(b, '待回验', '.team-demand');
  await shot(b, 'team');
  for (const width of [970, 670, 390, 320, 1550]) await fits(b, width);
  console.log('PASS 需求实时到达首页，转 AI 预览带齐定位、正文、回验条件和 V1，交单时自动发布 V2。');
  stage = '对照回验';
  await click(b, 'teamResult');
  await onScreen(b, '与关键版 V1 自动对照', '.cr-diff');
  const diff = await b.locator('.cr-diff').innerText();
  for (const item of ['MMN1 · W', '4u', '2u', '1.45', '1.26']) assert(diff.includes(item));
  await b.locator('.cr-diff').scrollIntoViewIfNeeded();
  await shot(b, 'verify');
  await review(b, 'verify');
  await onScreen(a, '已闭环', '.team-demand');
  await onScreen(b, '已闭环', '.team-demand');
  stage = '下载双端交接包';
  await download(a, 'circuit');
  await download(b, 'layout');
  console.log('PASS V1 → V2 参数和波形对照，图内回验、双端闭环、双份交接包下载。');
  await checkV13(browser);
  assert.deepEqual(failures, []);
}
(async () => {
  const browser = await chromium.launch({ channel: 'chrome', headless: true });
  try {
    console.log('Chrome ' + browser.version() + ' · V1.2 双独立 BrowserContext');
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
