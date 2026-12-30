'use strict';
// Keep browser authentication inside the original page. A controlled wrapper
// holds a *completed* response, or simulates a lost reply AFTER database commit.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(cfg.origin));
const clean = (msg) =>
  String(msg)
    .split(cfg.ticket)
    .join('[hidden]')
    .replace(/https?:\/\/[^\s"']+/gi, '[本机入口]')
    .replace(/[a-zA-Z0-9_-]{30,}/g, '[标识]');
let stage = '初始化';
// Replay the authenticated fixture's snapshots in the browser. None of the injected POSTs reach the ledger.
async function lifecycle(p, ctx, initial) {
  const L = (css) => p.locator(css);
  const list = await p.evaluate(async (id) => (await fetch('/api/core?read=reviews&project=' + id)).json(), cfg.a);
  const candidate = list.items.find((d) => d.state === 'proposed' && !d.baseHash);
  assert(candidate);
  const other = { ...initial, project: initial.projects.find((v) => v.id === cfg.b), cards: [], runs: [] };
  let state = structuredClone(initial), reviews = list, issued = 'test-start', postStatus = 400;
  Object.assign(state.runs[0], { state: 'asking', stale: false });
  Object.assign(state.runs[0].steps[0], { state: 'asking', pendingChoice: {
    question: '项目甲专用', options: [{ id: 'A', label: '待答复' }],
  } });
  let stateFault, hold, waiting;
  const reads = [], writes = [], ticks = [], watchFaults = [];
  const fault = (route, value) => value === 'network' ? route.abort('failed') :
    route.fulfill({ status: value, json: { error: '合成状态' }, headers: value === 429 ? { 'Retry-After': '9' } : {} });
  await p.route('**/api/core*', async (route) => {
    const req = route.request(), query = new URL(req.url()).searchParams, read = query.get('read');
    if (req.method() === 'POST') {
      const action = req.postDataJSON().action;
      if (action !== 'suggest') writes.push({ action, token: req.headers()['x-aw-token'] });
      return fault(route, action === 'suggest' ? 400 : postStatus);
    }
    if (read === 'collabWait') {
      ticks.push(query.get('tick'));
      if (watchFaults.length) return fault(route, watchFaults.shift());
      waiting = () => route.fulfill({ json: { changed: true } });
      return;
    }
    if (!['state', 'reviews'].includes(read)) return route.fallback();
    const headers = { 'X-AW-Token': read === 'state' ? issued : 'test-detail-must-not-rotate' };
    const json = read === 'state' ? state : reviews;
    reads.push(read);
    if (hold?.read === read) {
      const parked = hold;
      hold = null;
      parked.resolve(() => route.fulfill({ headers, json }));
      return;
    }
    if (read === 'state' && stateFault) {
      const value = stateFault;
      stateFault = null;
      return fault(route, value);
    }
    return json ? route.fulfill({ headers, json }) : route.fulfill({ status: 204, headers });
  });
  const frame = () => p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
  const pulse = () => p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  const park = async (read) => {
    const ready = new Promise((resolve) => { hold = { read, resolve }; });
    await Promise.all([p.waitForRequest((req) => new URL(req.url()).searchParams.get('read') === read), pulse()]);
    return ready;
  };
  const manual = async () => {
    await L('[data-do=refresh]').click();
    await p.waitForFunction(() => !document.querySelector('[data-do=refresh]').dataset.busy);
  };
  const poll = async () => {
    await Promise.all([p.waitForResponse((res) => new URL(res.url()).searchParams.get('read') === 'reviews'), pulse()]);
    await frame();
  };
  stage = '损坏快照与渲染异常';
  await p.goto(cfg.origin + '/');
  await L('#captureText').waitFor();
  assert.equal(await L('#project').inputValue(), cfg.a);
  await p.evaluate(() => {
    window.oldChoice = document.querySelector('#choiceSpot [data-choice]');
    oldChoice.querySelector('input').checked = true;
  });
  await L('#goalChip').click();
  await p.evaluate(() => {
    window.oldPanel = document.querySelector('#panelForm');
    oldPanel.elements.reason.value = '仅修改甲的目标';
  });
  await p.keyboard.press('Escape');
  await L('#nav [data-key=flow]').click();
  await p.evaluate(() => {
    window.oldFlow = document.querySelector('#flowForm');
    oldFlow.elements.task.value = '甲的预览';
  });
  await L('#nav [data-key=home]').click();
  await L('#captureText').fill('保留甲输入');
  for (const bad of [{ cards: {} }, { runs: null }, {}]) {
    state = { ...other, ...bad };
    reviews = { items: null };
    const before = reads.length;
    await manual();
    assert.deepEqual(reads.slice(before), Object.keys(bad).length ? ['state'] : ['state', 'reviews']);
    assert.equal(await L('#project').inputValue(), cfg.a);
    assert.equal(await L('#captureText').inputValue(), '保留甲输入');
    assert(await L('body.offline').count());
  }
  reviews = { items: [] };
  await p.evaluate(() => {
    window.oldCapture = document.querySelector('#captureForm');
    Object.defineProperty(document.querySelector('#content'), 'innerHTML', {
      configurable: true, set() { throw Error('模拟重绘失败'); },
    });
  });
  await manual();
  assert.equal(await L('#project').inputValue(), cfg.b);
  state = null;
  await poll();
  assert(await L('body.offline').count(), '204 不能把渲染失败的旧表单恢复为可写');
  await L('#saveNote').click();
  await p.evaluate(() => { delete document.querySelector('#content').innerHTML; });
  await poll();
  assert.equal(await L('body.offline').count(), 0);
  assert.equal(await L('#captureText').inputValue(), '');
  await p.evaluate(() => {
    for (const form of [oldCapture, oldFlow, oldPanel]) {
      document.body.append(form);
      form.dispatchEvent(new Event('submit', { cancelable: true }));
      form.remove();
    }
    document.body.append(oldChoice);
    oldChoice.querySelector('[data-do=answerChoice]').click();
    oldChoice.remove();
  });
  await frame();
  assert.deepEqual(writes, [], '恢复后旧 DOM 仍不能把甲的输入送到乙');
  console.log('PASS 不完整快照不提交，重绘失败跨 204 保持写保护，拒绝重新插回的随手记、预览、弹窗及拍板。');

  stage = '慢审阅清单与意见保护';
  state = initial;
  reviews = list;
  await manual();
  await L('#nav [data-key=review]').click();
  reviews = { ...list, items: list.items.filter((d) => d.id !== candidate.id) };
  const oldList = await park('reviews');
  reviews = list;
  await L('.tile[data-review="' + candidate.id + '"] [data-do=reviewOpen]').first().click();
  const note = L('#reviewPage textarea.cr-note'), approve = L('[data-review=approve]'), reject = L('[data-review=return]');
  await note.fill('意见尚未提交');
  await L('.cr-consent').check();
  if (await L('.cr-ack').count()) await L('.cr-ack').check();
  await oldList();
  await frame();
  assert(await approve.isEnabled() && await reject.isEnabled(), '旧清单不应覆盖打开审阅时的新清单');
  reviews = { ...list, items: list.items.map((d) => d.id === candidate.id ? { ...d, sourceCurrent: false } : d) };
  await poll();
  assert(await approve.isDisabled() && await reject.isDisabled());
  assert.equal(await note.inputValue(), '意见尚未提交');
  await note.fill('');
  reviews = list;
  await L('[data-review=close]').click();
  await L('#shell').waitFor();
  await L('#nav [data-key=home]').click();
  console.log('PASS 迟到清单不回退，审阅期间来源失效会锁定决定并保留意见。');

  stage = 'Token 世代与登录恢复';
  issued = 'test-late';
  const oldState = await park('state');
  issued = 'test-active';
  await manual();
  await oldState();
  await frame();
  const draft = '保留未经提交的工况记录'.repeat(250);
  await L('#captureText').fill(draft);
  const beforeHandshake = reads.length;
  issued = 'test-renewed';
  postStatus = 403;
  await L('#saveNote').click();
  await L('#toast').filter({ hasText: '再次确认' }).waitFor();
  assert.deepEqual(writes, [{ action: 'capture', token: 'test-active' }]);
  assert.deepEqual(reads.slice(beforeHandshake), ['state']);
  assert.equal(await L('#captureText').inputValue(), draft);
  postStatus = 401;
  await L('#saveNote').click();
  await L('#alert').filter({ hasText: '桌面启动器' }).waitFor();
  assert.equal(writes[1].token, 'test-renewed');
  const expiredAt = reads.length;
  await pulse();
  await manual();
  await frame();
  assert.equal(reads.length, expiredAt);
  assert.equal(await L('#captureText').inputValue(), draft);
  reviews = { items: [] };
  const login = await ctx.newPage();
  await login.goto(cfg.origin + '/entry');
  await login.evaluate(() => localStorage.setItem('aw-desk.access.v1', 'synthetic-renewal'));
  await p.waitForFunction(() => !document.body.classList.contains('offline'));
  // An idle sibling without a draft can be the first tab to learn about expiry.
  await login.evaluate(() => localStorage.setItem('aw-desk.access.v1', ''));
  await L('#alert').filter({ hasText: '桌面启动器' }).waitFor();
  await login.evaluate(() => localStorage.setItem('aw-desk.access.v1', 'synthetic-second-renewal'));
  await p.waitForFunction(() => !document.body.classList.contains('offline'));
  await login.close();
  assert.equal(await L('#captureText').inputValue(), draft);
  assert.equal(new URL(p.url()).pathname, '/');
  await L('#captureText').fill('');
  console.log('PASS 迟到响应不能回滚 Token，403 只握手一次且不重放，401 暂停轮询，新标签登录后保留长草稿。');

  stage = '协同通知与主轮询竞态';
  // Record only backoff delays. Advance them explicitly, leaving UI timers and real browser I/O alone.
  await p.evaluate(() => {
    const start = window.setTimeout, stop = window.clearTimeout;
    let serial = 0;
    window.retries = new Map();
    window.setTimeout = (fn, ms, ...args) => {
      if ((ms >= 1000 && ms <= 2500) || (ms >= 4000 && ms <= 5000 && ms !== 4600) || (ms >= 9000 && ms <= 9250)) {
        const key = --serial;
        retries.set(key, { ms, fire: () => { retries.delete(key); fn(...args); } });
        return key;
      }
      return start(fn, ms, ...args);
    };
    window.clearTimeout = (id) => { if (!retries.delete(id)) stop(id); };
  });
  const retry = async (min, fire = true) => {
    await p.waitForFunction((min) => [...retries.values()].some((v) => v.ms >= min && v.ms <= min * 1.25), min);
    if (fire) await p.evaluate((min) => [...retries.values()].find((v) => v.ms >= min && v.ms <= min * 1.25).fire(), min);
  };
  state = { ...other, collab: { ...other.collab, tick: 'one' } };
  await manual();
  await frame();
  assert.deepEqual(ticks, ['one']);
  const release = await park('state');
  const count = reads.filter((v) => v === 'state').length;
  await waiting();
  await p.waitForTimeout(220);
  assert.deepEqual(ticks, ['one']);
  await release();
  await retry(1000, false);
  assert.equal(reads.filter((v) => v === 'state').length, count + 1, '主刷新后必须补跑一次');
  assert.deepEqual(ticks, ['one'], 'tick 未推进不能立即重入长轮询');
  state = { ...other, collab: { ...other.collab, tick: 'two' } };
  watchFaults.push(429, 503, 'network');
  await retry(1000);
  await retry(9000);
  await retry(2000);
  await retry(4000, false);
  assert.deepEqual(ticks, ['one', 'two', 'two', 'two']);
  await p.evaluate(() => {
    Object.defineProperty(document, 'hidden', { value: true, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  assert.equal(await p.evaluate(() => retries.size), 0, '隐藏后仍有重询计时器');
  watchFaults.push(503);
  await p.evaluate(() => { delete document.hidden; });
  await pulse();
  await retry(1000, false);
  state = other;
  stateFault = 429;
  await manual();
  stateFault = 'network';
  await retry(9000);
  await retry(2000, false);
  stateFault = 503;
  await retry(2000);
  await retry(4000, false);
  stateFault = 503;
  await manual();
  await retry(1000, false);
  await manual();
  assert.equal(await p.evaluate(() => retries.size), 0);
  console.log('PASS 通知等待主刷新且只补跑一次，旧 tick 不重询，双通道遵守 Retry-After、指数退避、隐藏清理和手动重置。');
  stateFault = 401;
  await Promise.all([p.waitForURL(cfg.origin + '/entry'), pulse()]);
  console.log('PASS 无草稿的 401 仍跳转登录页。');

  stage = '存储限制';
  await p.addInitScript(() => {
    Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('不可用', 'SecurityError'); } });
  });
  await p.goto(cfg.origin + '/');
  await L('#captureForm').waitFor();
  await L('#routing').click();
  await L('#panelForm [name=theme]').selectOption('light');
  await L('#panelError').filter({ hasText: '未允许保存偏好' }).waitFor();
  assert.equal(await L('html').getAttribute('data-theme'), 'light');
  await p.route('**/api/session', (route) => route.fulfill({ json: { proof: 'x'.repeat(43) } }));
  await p.goto(cfg.origin + '/entry#synthetic');
  await L('#loginMessage').filter({ hasText: '请允许浏览器保存本机站点数据' }).waitFor();
  console.log('PASS 隐私设置阻止读取和保存凭据、主题及项目偏好时，页面仍可加载并临时切换主题。');
}
async function run(browser) {
  const ctx = await browser.newContext({
    acceptDownloads: true,
    locale: 'zh-CN',
    viewport: { width: 1450, height: 970 },
  });
  const p = await ctx.newPage(),
    errors = [];
  let downloads = 0,
    dispatches = 0,
    confirmed = 0;
  p.setDefaultTimeout(6500);
  p.on('pageerror', (e) => errors.push(clean(e.message)));
  p.on('download', () => downloads++);
  p.on('dialog', async (d) => {
    if (d.type() === 'confirm' && /切换项目|清空未提交|交接包包含/.test(d.message())) {
      confirmed++;
      await d.accept();
    } else {
      errors.push('意外弹窗');
      await d.dismiss();
    }
  });
  await ctx.route('**/*', (route) => {
    const req = route.request(),
      url = new URL(req.url());
    if (
      url.origin !== cfg.origin ||
      url.searchParams.get('id') === 'TEST' ||
      (url.pathname.startsWith('/api/') && !['/api/core', '/api/session'].includes(url.pathname))
    ) {
      errors.push('访问非隔离入口');
      return route.abort();
    }
    if (url.pathname === '/api/core' && req.method() === 'POST' && req.postDataJSON().action === 'dispatch')
      dispatches++;
    return route.continue();
  });
  const L = (css) => p.locator(css);
  const nav = (k) => L('#nav [data-do=nav][data-key="' + k + '"]').click();
  const capture = L('#captureText');
  const switchTo = async (id) => {
    if ((await L('#project').inputValue()) !== id) await p.selectOption('#project', id);
    await p.waitForFunction(
      (pid) => document.querySelector('#project')?.value === pid && !document.querySelector('#shell').inert,
      id,
    );
    await capture.waitFor();
  };
  await p.goto(cfg.origin + '/entry#' + cfg.ticket);
  await capture.waitFor();
  await switchTo(cfg.a);
  await p.evaluate(() => {
    const original = window.fetch.bind(window);
    const harness = (window.testRaces = { mode: '', responses: [], release: null });
    window.fetch = async (...args) => {
      const query = new URL(args[0], location.href);
      const body = args[1]?.method === 'POST' ? JSON.parse(args[1].body) : {};
      if (harness.nextProject && query.searchParams.get('read') === 'state') {
        const id = harness.nextProject;
        harness.nextProject = '';
        harness.mode = 'hold-new-list';
        return original('/api/core?read=state&project=' + id, { cache: 'no-store' });
      }
      const response = await original(...args);
      if (query.searchParams.get('read') === 'reviews' && harness.omitCandidateHash) {
        const data = await response.json();
        for (const item of data.items) if (item.state !== 'approved') item.currentHash = '';
        return Response.json(data);
      }
      if (body.action === 'capture') harness.responses.push({ rid: body.requestId, status: response.status });
      if (body.action === 'capture' && harness.mode === 'drop') {
        harness.mode = '';
        throw new TypeError('合成故障：已保存但未收到回执');
      }
      if (
        (body.action === 'capture' && harness.mode === 'hold-capture') ||
        (body.action === 'preview' && harness.mode === 'hold-preview') ||
        (query.searchParams.get('read') === 'reviews' && harness.mode === 'hold-new-list') ||
        (query.searchParams.get('read') === 'state' && harness.mode === 'hold-switch')
      ) {
        harness.mode = '';
        harness.lastStatus = response.status;
        await new Promise((resolve) => (harness.release = resolve));
        harness.release = null;
      }
      return response;
    };
    // Represent another authorized tab using the same ephemeral browser login.
    // Neither the entry grant nor a session header is copied into test output.
    harness.state = async (id) =>
      (await original('/api/core?read=state&project=' + id, { cache: 'no-store' })).json();
    harness.another = async (data) => {
      const state = await original('/api/core?read=state&project=' + data.projectId, { cache: 'no-store' });
      const reply = await original('/api/core', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-AW-Token': state.headers.get('X-AW-Token') },
        body: JSON.stringify({ ...data, requestId: crypto.randomUUID() }),
      });
      return reply.status;
    };
  });
  const set = (mode) =>
    p.evaluate((m) => {
      window.testRaces.mode = m;
    }, mode);
  const held = async () => {
    await p.waitForFunction(() => !!window.testRaces.release);
    assert.equal(await p.evaluate(() => testRaces.lastStatus), 200);
  };
  const release = async () => {
    await p.evaluate(() => testRaces.release());
    await p.waitForFunction(() => testRaces.release === null);
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
  };
  const read = () => p.evaluate((id) => testRaces.state(id), cfg.a);
  const other = (data) => p.evaluate((d) => testRaces.another(d), { projectId: cfg.a, ...data });
  const pulse = async () => {
    await Promise.all([
      p.waitForResponse((r) => new URL(r.url()).searchParams.get('read') === 'reviews'),
      p.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))),
    ]);
    await p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
  };
  stage = '保存回执丢失后重试';
  await set('drop');
  await capture.fill('模拟丢回执重试');
  await L('#saveNote').click();
  await p.waitForFunction(
    () => testRaces.responses.length === 1 && !document.querySelector('#saveNote').disabled,
  );
  const copies = async () => (await read()).cards.filter((row) => row.excerpt === '模拟丢回执重试').length;
  assert.equal(await copies(), 1);
  await Promise.all([
    p.waitForResponse((r) => new URL(r.url()).searchParams.get('read') === 'reviews'),
    L('[data-do=refresh]').click(),
  ]);
  await p.waitForFunction(() => !document.querySelector('[data-do=refresh]').dataset.busy);
  assert.equal(await capture.inputValue(), '模拟丢回执重试');
  await L('#saveNote').click();
  await p.waitForFunction(
    () => testRaces.responses.length === 2 && document.querySelector('#captureText')?.value === '',
  );
  assert(
    await p.evaluate(
      () =>
        testRaces.responses.every((item) => item.status === 200) &&
        testRaces.responses[0].rid === testRaces.responses[1].rid,
    ),
  );
  assert.equal(await copies(), 1);
  console.log('PASS 服务已提交、浏览器丢失答复。刷新重试沿用同一请求编号，只有一张卡。');

  stage = '迟到回执与项目切换';
  await set('hold-capture');
  await capture.fill('甲的延迟保存');
  await L('#saveNote').click();
  await held();
  await capture.fill('甲的新草稿不得流入乙');
  await nav('memory');
  await switchTo(cfg.b);
  assert(confirmed >= 1);
  assert.equal(await capture.inputValue(), '');
  await capture.fill('乙的独立草稿');
  await release();
  assert.equal(await L('#project').inputValue(), cfg.b);
  assert.equal(await capture.inputValue(), '乙的独立草稿');
  await nav('memory');
  await nav('home');
  assert.equal(await capture.inputValue(), '乙的独立草稿');
  assert.equal((await p.evaluate((key) => testRaces.state(key), cfg.b)).cards.length, 0);
  await set('hold-switch');
  await p.selectOption('#project', cfg.a);
  await held();
  assert(await L('#shell').evaluate((node) => node.inert));
  await release();
  await switchTo(cfg.a);
  assert.equal(await capture.inputValue(), '');
  console.log('PASS 甲项目迟到的回执没有覆盖乙项目新草稿，载入项目期间禁止编辑。');

  stage = '编辑期间另一窗口有更新';
  await capture.fill('编辑中，不能被刷新覆盖');
  assert.equal(await other({ action: 'capture', body: '独立窗口新增知识', state: 'draft' }), 200);
  await pulse();
  assert.equal(await capture.inputValue(), '编辑中，不能被刷新覆盖');
  await L('#breadcrumb').click();
  await pulse();
  await L('#content').filter({ hasText: '独立窗口新增知识' }).waitFor();
  assert.equal(await capture.inputValue(), '编辑中，不能被刷新覆盖');
  await capture.fill('');
  console.log('PASS 另一窗口新增知识后，编辑草稿保留，失焦和下一轮同步后提醒可见。');

  stage = '版本下载竞态';
  await nav('runs');
  await L('#content [data-do=run][data-key="' + cfg.run + '"]')
    .first()
    .click();
  const old = L('#panelForm .task-block').last();
  const download = old.locator('[data-do=jobPage][data-key="' + cfg.card + '"]');
  await download.waitFor();
  assert.match(await old.locator(':scope>summary').innerText(), /V1/);
  assert.equal(await download.getAttribute('data-rev'), '1');
  assert.match(await download.getAttribute('data-sha'), /^[a-f0-9]{64}$/);
  const original = (await read()).runs[0].steps.at(-1);
  assert.equal(
    await other({
      action: 'work',
      op: 'return',
      id: cfg.card,
      rev: original.rev,
      confirmed: true,
      note: '第二窗口修订',
    }),
    200,
  );
  await p.waitForFunction(
    async (pid) => (await testRaces.state(pid)).runs[0].steps.at(-1).resultVersion === 2,
    cfg.a,
  );
  assert.match(await old.locator(':scope>summary').innerText(), /V1/);
  const [stale] = await Promise.all([
    p.waitForResponse((r) => new URL(r.url()).searchParams.get('read') === 'page'),
    download.click(),
  ]);
  assert.equal(stale.status(), 409);
  const query = new URL(stale.url()).searchParams;
  assert.equal(query.get('rev'), '1');
  assert.equal(query.get('sha'), await download.getAttribute('data-sha'));
  assert.equal(downloads, 0);
  await p.keyboard.press('Escape');
  console.log('PASS 第二处已生成 V2，V1 窗口下载带原版号和指纹，收到 409，没有文件错发。');

  stage = '连续追问';
  await L('[data-do=refresh]').click();
  await p.waitForFunction(() => !document.querySelector('[data-do=refresh]').dataset.busy);
  await L('#content [data-do=run][data-key="' + cfg.run + '"]').first().click();
  for (const note of ['先核对参考单位', '接着说明上次的口径']) {
    stage = '连续追问 · ' + note;
    await old.locator('[data-do=operate][data-key$="|ask"]').click();
    await L('#panelForm [name=note]').fill(note);
    await L('#panelForm [name=confirm]').check();
    await L('#confirmAction').click();
    await old.locator('.lineage').filter({ hasText: '合成答复 · ' + note }).waitFor({ state: 'attached' });
    assert.match(await old.locator(':scope>summary').innerText(), /V2/);
  }
  await p.keyboard.press('Escape');
  console.log('PASS 同一输入连续追问两次，答复可回看，交付保持 V2。');

  stage = '预览等待期间改目标';
  await nav('flow');
  const task = L('#flowForm [name=task]');
  await task.fill('旧的工作目标');
  await set('hold-preview');
  await L('#preview').click();
  await held();
  await task.fill('已修订的工作目标');
  await release();
  await p.waitForFunction(() => !document.querySelector('#preview').disabled);
  assert.equal(await L('#panel[open]').count(), 0);
  assert.equal(await task.inputValue(), '已修订的工作目标');
  await L('#preview').click();
  const current = L('#panel[open]');
  await current.waitFor();
  assert.match(await current.innerText(), /已修订的工作目标/);
  assert.doesNotMatch(await current.innerText(), /旧的工作目标/);
  assert(await current.locator('#confirmAction').isDisabled());
  assert.equal(dispatches, 0);
  assert.deepEqual(errors, []);
  console.log('PASS 慢预览不会覆盖修订或打开旧版派工；重新预览只显示新目标，未启动工作。');
  await p.keyboard.press('Escape');
  await nav('review');
  stage = '同对象候选与项目切换';
  const open = () => L('.tile[data-review="' + cfg.material + '"] [data-do=reviewOpen]').first().click();
  const propose = (subject, baseHash) =>
    other({ action: 'stage', proposal: { subject, baseHash, title: '合成候选', summary: '另一窗口' } });
  assert.equal(await propose('独立对象', ''), 200);
  await open();
  await L('[data-review=revise]').waitFor();
  await L('[data-review=close]').click();
  await L('#shell').waitFor();
  assert.equal(await propose('STRASSE I', cfg.baseHash), 200);
  await p.evaluate(() => (testRaces.omitCandidateHash = true));
  await open();
  await L('#reviewPage .cr-root').waitFor();
  assert.equal(await L('[data-review=revise],[data-review=restore]').count(), 0);
  await p.evaluate((id) => {
    testRaces.omitCandidateHash = false;
    testRaces.nextProject = id;
    document.dispatchEvent(new Event('visibilitychange'));
  }, cfg.b);
  await held();
  assert(await L('#reviewPage').isHidden());
  assert.equal(await L('#reviewPage > *').count(), 0);
  await release();
  await capture.waitFor();
  assert.equal(await L('#project').inputValue(), cfg.b);
  assert(!(await L('body').innerText()).includes('甲项目审阅专用'));
  console.log('PASS 同名候选跨窗口按规范化对象识别，项目切换时先销毁审阅页再载入新首页。');

  stage = '导出脱敏定位';
  const item = (await read()).cards.find((v) => v.excerpt === '独立窗口新增知识');
  const secret = 'token=synthetic_export_guard';
  assert.equal(await other({ action: 'revise', id: item.id, rev: item.rev, tags: [secret], reason: '定位' }), 200);
  await switchTo(cfg.a);
  await L('#export').click();
  await L('#toast').filter({ hasText: item.code + '@r2 的标签' }).waitFor();
  assert(!(await L('#toast').innerText()).includes(secret));
  assert.equal(downloads, 0);
  assert.deepEqual(errors, []);
  console.log('PASS 阻止敏感字段下载，仅提示安全卡号、修订和标签字段。');
  stage = '唯一 AI 卡变更目标并人工重验';
  await switchTo(cfg.rootProject);
  const head = L('#content article[data-card]');
  assert.equal(await head.count(), 1);
  assert.match(await head.innerText(), /K001 · R2/);
  await L('#content [data-do=goal]').click();
  const field = (name) => L('#panel[open] [name="' + name + '"]');
  await field('goal').fill('核实新版规格');
  await field('reason').fill('更新目标');
  await L('#confirmAction').click();
  await head.getByRole('button', { name: '重验修订' }).click();
  await field('source').waitFor();
  assert.equal(await field('ref').count(), 0);
  assert((await field('source').inputValue()).trim());
  assert.match(await current.innerText(), /核实后的外部依据/);
  let submissions = 0;
  p.on('request', (r) => {
    if (r.method() === 'POST' && r.postDataJSON().action === 'revise') submissions++;
  });
  await field('reason').fill('　 ');
  await L('#confirmAction').click();
  await L('#panelError').filter({ hasText: '请填写修订原因' }).waitFor();
  await field('source').fill('　 ');
  await field('reason').fill('已对照新规格核实原结论');
  await L('#confirmAction').click();
  await L('#panelError').filter({ hasText: '重验修订须勾选现行依据卡，或写明核实后的外部依据与定位。' }).waitFor();
  assert.equal(submissions, 0);
  await field('source').fill('Datasheet R2 第 7 页');
  await field('active').check();
  await L('#confirmAction').click();
  await head.filter({ hasText: 'K001 · R3' }).filter({ hasText: '现行' }).waitFor();
  assert.equal(submissions, 1);
  const [file] = await Promise.all([p.waitForEvent('download'), L('#export').click()]);
  assert.equal(await file.failure(), null);
  assert(file.suggestedFilename().endsWith('.zip'));
  assert.deepEqual(errors, []);
  console.log('PASS K001 目标变更后仅凭外部定位重验至 R3，空白输入未发送，交接包可下载。');
  await lifecycle(p, ctx, await read());
  assert.deepEqual(errors, []);
  await ctx.close();
}
(async () => {
  const browser = await pw.chromium.launch({ headless: true, channel: process.env.AW_CHANNEL || 'chrome' });
  try {
    console.log('Chrome ' + browser.version() + ' · 独立时序检查');
    await run(browser);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(stage, clean(e.stack || e.message));
  process.exitCode = 1;
});
