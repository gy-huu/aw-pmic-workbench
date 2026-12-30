'use strict';
// Python owns the only temporary origin, the in-memory executor, and the one-use entry grant.
const assert = require('node:assert/strict'),
  fs = require('node:fs'),
  path = require('node:path');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const cfg = JSON.parse(fs.readFileSync(0, 'utf8')),
  base = cfg.origin;
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(base));
const writes = [],
  errors = [],
  counts = [],
  widthFailures = [];
let phase = '入口';
async function run(browser) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 930 }, locale: 'zh-CN' });
  page.setDefaultTimeout(6200);
  const l = (sel) => page.locator(sel),
    click = (sel) => l(sel).click();
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('dialog', async (d) => {
    errors.push('unexpected prompt');
    await d.dismiss();
  });
  await page.route('**/*', (route) => {
    const req = route.request(),
      url = new URL(req.url());
    const api = url.pathname.startsWith('/api/');
    const allowed =
      !api ||
      ['/api/feed', '/api/session', '/api/task', '/api/recompute', '/api/action'].includes(
        url.pathname,
      ) ||
      (url.pathname === '/api/engineering' && url.search === '?summary=1' && req.method() === 'GET');
    if (url.origin !== base || !allowed) {
      errors.push('非测试范围请求');
      return route.abort();
    }
    if (req.method() === 'POST' && url.pathname === '/api/action') writes.push(req.postDataJSON());
    if (req.method() === 'POST' && url.pathname === '/api/recompute')
      counts.push(req.postDataJSON().rows.length);
    return route.continue();
  });
  const criteria =
    (key, method = 'POST') =>
    (res) =>
      new URL(res.url()).pathname === '/api/' + key && res.request().method() === method;
  const width = async (name) => {
    for (const [width, height] of [
      [320, 765],
      [1440, 930],
    ]) {
      await page.setViewportSize({ width, height });
      await page.evaluate(
        () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))),
      );
      const issues = await page.evaluate(() => {
        const list = [
          document.documentElement,
          ...document.querySelectorAll(
            '#home,#review,#paper,#taskHead,#decision,#controls,#order,#limits,#excerptPanel,' +
              '.reportSource,.reportChecks,dialog[open],#sheet,#awCalc[open] .ac-frame,.ac-scroll,#acReview,.raw',
          ),
        ];
        return list
          .filter((n) => n.clientWidth && n.scrollWidth > n.clientWidth + 1)
          .map((n) => [n.id || n.className || n.tagName, n.clientWidth, n.scrollWidth]);
      });
      if (issues.length) widthFailures.push({ name, width, issues });
      if (process.env.AW_REPORT_SHOT === name + '-' + width) {
        console.log('SCREEN ' + (await page.screenshot()).toString('base64'));
      }
    }
  };
  const recompute = async (expected) => {
    const [res] = await Promise.all([page.waitForResponse(criteria('recompute')), click('#acRun')]);
    assert.equal(res.status(), 200);
    await l('.ac-row[data-status]').last().waitFor();
    const statuses = await l('.ac-row').evaluateAll((nodes) => nodes.map((n) => n.dataset.status));
    assert.deepEqual(statuses, expected);
  };
  const confirm = async (name) => {
    const [res] = await Promise.all([page.waitForResponse(criteria('action')), click('#ok')]);
    assert.equal(res.status(), 200, '操作失败 ' + name);
    assert.equal(res.request().postDataJSON().action, name);
    await l('#modal').waitFor({ state: 'hidden' });
    return res.request().postDataJSON();
  };
  const detail = async () =>
    page.evaluate(async () => {
      const r = await fetch('/api/task?id=W-001', { cache: 'no-store' });
      if (!r.ok) throw Error('任务快照不可读取');
      return r.json();
    });
  const original = async (text) => {
    await click('#paper [data-action=raw]');
    assert((await l('#modal .raw').textContent()).includes(text));
    await width('original');
    await page.keyboard.press('Escape');
  };
  await page.goto(base + '/entry#' + cfg.ticket);
  await l('#pulse')
    .filter({ hasText: /已连接/ })
    .waitFor({ state: 'attached' });
  assert.equal(new URL(page.url()).hash, '');
  await click('#staff [data-center="研发中心"]');
  await click('#staff [data-dept="电路设计部"]');
  await click('#staff [data-employee=design]');
  assert.match(await l('#targetTitle').innerText(), /样本岗/);

  phase = '三行本机复算和明确追加';
  await page.fill('#goal', '隔离核对目标');
  await click('#calcOpen');
  await click('#acPaste');
  await page.fill('#acSource', JSON.stringify(cfg.rows));
  await click('#acImport');
  assert.equal(await l('.ac-row').count(), 3);
  const firstStates = ['pass', 'mismatch', 'invalid'];
  await recompute(firstStates);
  assert.equal(await l('#acRows input[type=checkbox]').count(), 2);
  assert(await l('#acPreview').isDisabled());
  await width('calc');
  await l('#acSelect').check();
  await click('#acPreview');
  assert.match(await l('#acText').innerText(), /超差/);
  assert.doesNotMatch(await l('#acText').innerText(), /测试分母/);
  assert.equal(await l('#goal').inputValue(), '隔离核对目标');
  await width('append');
  await click('#acBack');
  assert.equal(await l('#goal').inputValue(), '隔离核对目标');
  await click('#acPreview');
  await click('#acConfirm');
  const goal = await l('#goal').inputValue();
  assert(goal.startsWith('隔离核对目标\n\n'));
  assert.match(goal, /选入 2\/3 行/);
  assert.doesNotMatch(goal, /测试分母/);
  assert.equal(writes.length, 0);
  console.log('PASS 多行复核通过、超差、无效各 1 行，预览不改变目标，手动追加 2 行，未派工。');

  phase = '摘录和项目授权';
  await click('#limits summary');
  await l('#longMode').check();
  await page.fill('#excerptSource', '合成资料 A');
  await page.fill('#excerptVersion', 'R1');
  await page.fill('#excerptBody', cfg.source);
  await page.fill('#newProject', '隔离工程');
  await width('excerpt');
  await click('#send');
  await l('#toast')
    .filter({ hasText: /核对摘录授权/ })
    .waitFor();
  assert.equal(await l('#modal[open]').count(), 0);
  await l('#excerptOK').check();
  await page.fill('#excerptVersion', 'R2');
  assert(!(await l('#excerptOK').isChecked()));
  await l('#excerptOK').check();
  await page.fill('#excerptBody', cfg.source + '暂存变化');
  assert(!(await l('#excerptOK').isChecked()));
  await page.fill('#excerptBody', cfg.source);
  await l('#excerptOK').check();
  await page.fill('#newProject', '独立复验');
  assert(!(await l('#excerptOK').isChecked()));
  await l('#excerptOK').check();
  await click('#send');
  await click('#modal .reportSource summary');
  assert.equal(await l('#modal .reportSource pre').textContent(), cfg.source);
  await width('confirm');
  assert.equal(writes.length, 0);
  await page.keyboard.press('Escape');
  assert.equal(writes.length, 0);
  await click('#send');
  const submitted = await confirm('create');
  assert.equal(submitted.reportMode, 'engineering');
  assert.deepEqual(submitted.workers, ['design']);
  assert.equal(submitted.goal, goal);
  assert.deepEqual(submitted.evidence, {
    label: '合成资料 A',
    version: 'R2',
    text: cfg.source,
    confirmed: true,
  });
  assert.equal(submitted.project, '独立复验');
  assert.equal(await l('#excerptBody').inputValue(), '');
  assert(!(await l('#excerptOK').isChecked()));
  assert(!(await l('#longMode').isChecked()));
  console.log('PASS 无授权不提交，改版和换项目重置授权，预览不派工，确认后清空摘录。');

  phase = '首版复算与禁止接收';
  const job = l('#jobs [data-task="W-001"]').first();
  await job.filter({ hasText: /待我决策/ }).waitFor();
  await job.click();
  await l('#paper .reportChecks').waitFor();
  await click('#paper .reportSource summary');
  assert((await l('#paper .reportSource').innerText()).includes(cfg.digest));
  assert(!(await l('#paper').textContent()).includes('SYNTHETIC_SOURCE_74C2'));
  assert.match(await l('#paper .reportChecks summary').innerText(), /2 项需核对/);
  assert.equal(await l('#controls [data-action=approve]').count(), 0);
  assert.equal(await l('#controls [data-action=cross]').count(), 0);
  assert.match(await l('#explain').innerText(), /不能接收/);
  await width('blocked');
  await original(cfg.v1);
  const v1 = await detail();
  assert.equal(v1.sourceDigest, cfg.digest);
  assert.equal(v1.state, 'review');
  assert.equal(v1.reportMode, 'engineering');
  assert(v1.mathPending);
  assert(!Object.hasOwn(v1, 'frozenExcerpt'));
  assert(!JSON.stringify(v1).includes('SYNTHETIC_SOURCE_74C2'));
  assert.deepEqual(
    v1.history.find((e) => e.kind === 'result').checks.map((c) => c.status),
    firstStates,
  );
  const rejected = await page.evaluate(async (rev) => {
    const feed = await fetch('/api/feed?after=', { cache: 'no-store' });
    const response = await fetch('/api/action', {
      method: 'POST',
      cache: 'no-store',
      headers: { 'X-AW-Token': feed.headers.get('X-AW-Token'), 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'approve', id: 'W-001', rev, requestId: crypto.randomUUID() }),
    });
    return { status: response.status, error: (await response.json()).error || '' };
  }, v1.rev);
  assert.equal(rejected.status, 400);
  assert.match(rejected.error, /复算|核算|差异/);
  assert.equal((await detail()).rev, v1.rev);
  phase = '复核表精确回填';
  await click('#paper [data-action=inspectCalc]');
  await l('#awCalc[open]').waitFor();
  const preset = async () =>
    l('.ac-row').evaluateAll((rows) =>
      rows.map((row) =>
        Object.fromEntries(
          ['label', 'expression', 'claimed', 'tolerance', 'unit'].map((k) => [
            k,
            row.querySelector('[name=' + k + ']').value,
          ]),
        ),
      ),
    );
  assert.equal(counts.length, 1);
  assert.deepEqual(await preset(), cfg.rows);
  await recompute(firstStates);
  await width('again');
  await click('#acClose');
  console.log('PASS 已核对摘录 SHA-256 和原始 aw-calc 围栏，错误稿禁止接收，复算弹窗按版回填。');
  phase = '退回并接收修订版';
  await page.fill('#note', '按原名修正差异和无效的算式。');
  await click('#controls [data-action=return]');
  const revised = await confirm('return');
  assert.equal(revised.id, 'W-001');
  await l('#controls [data-action=approve]').waitFor({ timeout: 9000 });
  await l('#paper .reportChecks summary')
    .filter({ hasText: /3 项算术一致/ })
    .waitFor();
  await original(cfg.v2);
  await click('#paper .reportChecks summary');
  await click('#paper [data-action=inspectCalc]');
  assert.deepEqual(await preset(), cfg.fixed);
  await recompute(['pass', 'pass', 'pass']);
  await click('#acClose');
  await width('correct');
  await page.selectOption('#pick', '0');
  await l('#paper .reportChecks summary')
    .filter({ hasText: /2 项需核对/ })
    .waitFor();
  assert.equal(await l('#controls [data-action=approve]').count(), 0);
  await click('#paper [data-action=inspectCalc]');
  assert.deepEqual(await preset(), cfg.rows);
  await click('#acClose');
  await click('#controls [data-action=latest]');
  await click('#controls [data-action=approve]');
  await width('accept');
  await confirm('approve');
  await l('#taskHead')
    .filter({ hasText: /已通过/ })
    .waitFor();
  await width('approved');
  const accepted = await detail();
  assert.equal(accepted.state, 'approved');
  assert.equal(accepted.sourceDigest, cfg.digest);
  assert(!JSON.stringify(accepted).includes('SYNTHETIC_SOURCE_74C2'));
  assert.deepEqual(
    accepted.history.filter((e) => e.kind === 'approve').map((e) => e.version),
    [2],
  );
  assert.deepEqual(
    writes.map((r) => r.action),
    ['create', 'approve', 'return', 'approve'],
  );
  assert.deepEqual(counts, [3, 3, 3]);
  assert.deepEqual(errors, []);
  assert.deepEqual(widthFailures, [], '横向溢出 ' + JSON.stringify(widthFailures));
  console.log('PASS 修订后 3 行通过，重选 V1 仍不可接收，接收 V2，320 与 1440 宽度无横向滚动。');
}
(async () => {
  const browser = await pw.chromium.launch({
    channel: process.env.AW_CHANNEL || 'chrome',
    headless: true,
  });
  try {
    console.log('Chrome ' + browser.version());
    await run(browser);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  const clean = (msg) =>
    String(msg)
      .split(cfg.ticket)
      .join('[已隐藏]')
      .replace(/https?:\/\/[^\s"']+/gi, '[回环入口]');
  console.error(phase, clean(e.stack || e));
  if (widthFailures.length) console.error(JSON.stringify(widthFailures));
  if (errors.length) console.error(clean(errors.join(',')));
  process.exitCode = 1;
});
