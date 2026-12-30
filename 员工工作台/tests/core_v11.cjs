'use strict';
// Run only via core_v11.py. The temporary entry grant and synthetic API key stay off argv and logs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const pw = require('playwright');
const cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
const base = cfg.origin;
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(base));
assert(![18743, 18745, 8743].includes(Number(new URL(base).port)));
const errors = [], requests = [], checks = [];
const sensitive = (s) => [cfg.ticket, cfg.key, cfg.key.slice(0, 9), cfg.key.slice(-10)].some((v) => s.includes(v));
let stage = '隔离入口';

async function test(browser) {
  const ctx = await browser.newContext({ acceptDownloads: true, viewport: { width: 1440, height: 960 }, locale: 'zh-CN' });
  ctx.setDefaultTimeout(12000);
  ctx.on('page', (p) => p.on('pageerror', () => errors.push('浏览器脚本异常')));
  await ctx.route('**/*', (route) => {
    const req = route.request(), url = new URL(req.url());
    if (url.protocol === 'blob:') return route.continue();
    if (url.origin !== base || sensitive(req.url()) || url.searchParams.get('id') === 'TEST' ||
        (url.pathname.startsWith('/api/') && !['/api/core', '/api/session'].includes(url.pathname))) {
      errors.push('非隔离请求');
      return route.abort();
    }
    if (url.pathname === '/api/core' && req.method() === 'POST') {
      const action = req.postDataJSON().action;
      if (!['saveModelRouting', 'saveProviderKey', 'preview', 'dispatch', 'answerChoice', 'work'].includes(action) ||
          (action === 'work' && req.postDataJSON().op !== 'retry') ||
          (action !== 'saveProviderKey' && sensitive(req.postData()))) {
        errors.push('意外的提交内容');
        return route.abort();
      }
      requests.push(action);
    }
    return route.continue();
  });
  const p = await ctx.newPage();
  p.on('response', (res) => {
    if (new URL(res.url()).pathname !== '/api/core' || res.status() === 204 ||
        !res.headers()['content-type']?.includes('json')) return;
    checks.push(res.text().then((s) => { if (sensitive(s)) errors.push('密钥回显'); }).catch(() => {}));
  });
  p.on('dialog', async (d) => {
    if (d.type() === 'confirm' && /交接包包含|清除本机保存/.test(d.message())) return d.accept();
    errors.push('意外确认框');
    await d.dismiss();
  });
  const L = (sel) => p.locator(sel);
  const nav = (key) => L('#nav [data-key="' + key + '"]').click();
  const dialog = L('#panel[open]');
  const close = async () => {
    await dialog.locator('[data-do=close]').first().click();
    await dialog.waitFor({ state: 'hidden' });
  };
  const mutation = async (action, selector) => {
    const [res] = await Promise.all([
      p.waitForResponse((r) => new URL(r.url()).pathname === '/api/core' && r.request().method() === 'POST' &&
        r.request().postDataJSON().action === action),
      L(selector).click(),
    ]);
    const response = await res.text();
    assert(!sensitive(response), '敏感字段出现在回执');
    assert(res.ok(), '请求失败 ' + action + ' HTTP ' + res.status());
    return JSON.parse(response);
  };
  const view = () => p.evaluate(async (id) => (await fetch('/api/core?read=state&project=' + id)).json(), cfg.project);
  const fit = async (width) => {
    await p.setViewportSize({ width, height: width < 680 ? 850 : 960 });
    const overflow = await p.evaluate(() => [document.documentElement, ...document.querySelectorAll(
      '#shell,#content,#panel[open],#panel[open] .inside,.choice-card,.route-row')].filter(
        (node) => node.clientWidth && node.scrollWidth > node.clientWidth + 2)
      .map((node) => [node.id || node.className, node.clientWidth, node.scrollWidth]));
    assert.deepEqual(overflow, [], '页面超出视口 ' + JSON.stringify(overflow));
  };
  const screenshot = async (name) => {
    if (process.env.AW_UI_SHOTS) await p.screenshot({ path: path.join(process.env.AW_UI_SHOTS, name + '.png') });
  };
  await p.goto(base + '/entry#' + cfg.ticket);
  await L('#captureText').waitFor();
  assert.equal(await L('#project').inputValue(), cfg.project);
  stage = '凭据写入与清除';
  await L('#routing').click();
  await L('#providerKey').waitFor();
  assert.equal(await L('#providerKey').getAttribute('type'), 'password');
  assert.equal(await L('#providerKey').getAttribute('name'), null);
  const saveKey = async () => {
    await L('#providerKey').fill(cfg.key);
    const receipt = await mutation('saveProviderKey', '[data-do=saveProviderKey]');
    assert.deepEqual(receipt.gemini, { configured: true, source: 'vault' });
    assert.equal(await L('#providerKey').inputValue(), '');
    await L('#keyStatus').filter({ hasText: '已配置' }).waitFor();
  };
  await saveKey();
  await mutation('saveProviderKey', '#clearProviderKey');
  await L('#keyStatus').filter({ hasText: '未配置' }).waitFor();
  await saveKey();
  assert(!sensitive(await p.evaluate(() => JSON.stringify([localStorage, sessionStorage]))));
  stage = '中心与岗位模型设置';
  const row = (level, name) => `[data-level="${level}"][data-route="${name}"]`;
  const choose = (sel, key, value) => L(sel + ' [data-setting=' + key + ']').selectOption(value);
  const center = row('centers', '技术中心'), department = row('departments', '合成预研部');
  const emptyCustom = async (selector, title) => {
    await choose(selector, 'model', 'custom');
    await L(selector + ' [data-setting=custom]').fill('    ');
    await L('#confirmAction').click();
    await L('#panelError').filter({ hasText: '请填写 ' + title + ' 的自定义模型标识。' }).waitFor();
    assert.equal(requests.filter((a) => a === 'saveModelRouting').length, 0);
  };
  await emptyCustom(row('global', ''), '全局默认');
  await choose(row('global', ''), 'model', 'gpt-6.3-astra');
  await emptyCustom(center, '技术中心');
  await choose(center, 'provider', 'gemini');
  await choose(center, 'model', 'gemini-4-neon');
  await choose(center, 'effort', 'high');
  await fit(390);
  await fit(1440);
  await screenshot('route');
  await L('[data-group=departments] summary').click();
  await emptyCustom(department, '合成预研部');
  await choose(department, 'model', 'gemini-helium');
  await choose(department, 'effort', 'xhigh');
  await L('[data-group=workers] summary').click();
  await emptyCustom(row('workers', 'tech_challenge'), '样本10 · 独立复核');
  await choose(row('workers', 'tech_challenge'), 'provider', 'gemini');
  await choose(row('workers', 'tech_challenge'), 'model', 'gemini-4-carbon');
  await choose(row('workers', 'tech_challenge'), 'effort', 'xhigh');
  await choose(row('workers', 'design'), 'effort', 'high');
  const routing = (await mutation('saveModelRouting', '#confirmAction')).modelRouting;
  assert.equal(routing.centers['技术中心'].model, 'gemini-4-neon');
  assert.equal(routing.departments['合成预研部'].model, 'gemini-helium');
  assert.equal(routing.workers.design.effort, 'high');
  await dialog.waitFor({ state: 'hidden' });
  await p.reload();
  await L('#captureText').waitFor();
  assert.deepEqual((await view()).modelRouting, routing);
  console.log('PASS 网页保存、清除及重存密钥，中心 / 部门 / 岗位异构路由刷新后可回读。');

  stage = '授权目录与预览';
  await nav('flow');
  await L('#flowForm [name=task]').fill('核对软启动方案并比较备选工况');
  await L('#systemRead summary').click();
  await L('[name=authorizeSystem]').check();
  await L('[name=systemRoots]').fill(cfg.materials);
  const pack = await mutation('preview', '#preview');
  await dialog.waitFor();
  assert.deepEqual(pack.blockers, []);
  assert.equal(pack.steps[0].resolvedModel.effort, 'high');
  assert.equal(pack.steps[0].resolvedModel.model, 'gemini-helium');
  assert.equal(pack.steps[3].resolvedModel.model, 'gemini-4-carbon');
  assert.equal(pack.steps[2].resolvedModel.effort, 'high');
  assert.equal(pack.steps[1].resolvedModel.provider, 'codex');
  assert.equal(pack.systemRoots[0].count, 3);
  assert((await dialog.locator('.grant-preview').textContent()).includes('3 个候选工程文件'));
  assert(pack.steps.every((s) => !s.text.includes('rareFixture47')));
  assert.equal(await dialog.locator('[data-preview-worker] .model-label').count(), 5);
  assert((await dialog.locator('.grant-preview').textContent()).includes(cfg.materials));
  assert.equal(pack.previewDigest, pack.digest);
  await fit(390);
  await fit(1440);
  await screenshot('preview');
  await L('[name=allow]').check();
  const job = await mutation('dispatch', '#confirmAction');
  const modal = L('#panelForm[data-runid="' + job.id + '"]');
  stage = '运行中检索与选择题';
  await modal.locator('.choice-card').waitFor();
  assert((await modal.locator('.agent-trail').first().textContent()).includes('K001@r1'));
  await modal.locator('.read-audit summary').click();
  assert.equal(await modal.locator('.read-audit tbody tr').count(), 3);
  const auditRows = await modal.locator('.read-audit tbody tr').allTextContents();
  assert(auditRows[0].includes('仅列目录 · 3 项') && !auditRows[0].includes('top.scs'));
  assert(auditRows[1].includes('已返回命中摘要') && auditRows[1].includes('R1/top.scs'));
  assert(auditRows[2].includes('2–2') && auditRows[2].includes('R1/top.scs'));
  assert(!auditRows.some((r) => r.includes('skip.log') || r.includes('parse.py')));
  const paused = (await view()).runs[0];
  assert.equal(paused.state, 'asking');
  assert.equal(paused.steps[0].agentSteps.length, 5);
  assert(!JSON.stringify(paused).includes('RTEST out'));
  assert(!Object.hasOwn(paused.steps[0], 'agentState'));
  await screenshot('choice-detail');
  await close();
  await nav('home');
  const box = L('#choiceSpot .choice-card');
  await box.waitFor();
  await L('#roles .worker.asking').waitFor();
  assert((await box.textContent()).includes('不同') || (await box.textContent()).includes('偏置'));
  await box.locator('[value=A]').check();
  await box.locator('[value=B]').check();
  await box.locator('textarea').fill('同时记录峰值');
  await L('[data-do=refresh]').click();
  await box.locator('[value=A]:checked').waitFor();
  assert.equal(await box.locator('textarea').inputValue(), '同时记录峰值');
  await fit(390);
  await screenshot('choice-mobile');
  await fit(1440);
  await screenshot('choice-home');
  await mutation('answerChoice', '#choiceSpot [data-do=answerChoice]');
  await box.waitFor({ state: 'hidden' });
  stage = '答题后 429，点重试并续跑第 6 步';
  await p.waitForFunction(() => document.querySelector('#runNow')?.textContent.includes('未完成'),
    null, { timeout: 24000 });
  const failed = (await view()).runs[0].steps[0];
  assert.equal(failed.state, 'failed');
  assert.equal(failed.attempts, 1);
  assert.equal(failed.pendingChoice, null);
  assert.equal(failed.sysReadChars, paused.steps[0].sysReadChars);
  await L('#runNow [data-do=run]').first().click();
  await modal.locator('[data-key="W-001|retry"]').click();
  await dialog.locator('[name=confirm]').check();
  await mutation('work', '#confirmAction');
  await modal.getByText(/5\/5 步已交付/).first().waitFor({ timeout: 24000 });
  await close();
  const data = await view();
  const candidate = data.cards.find((c) => c.origin === 'worker');
  assert(candidate && candidate.state === 'draft' && !candidate.stale);
  assert.equal(candidate.refs[0].id, data.cards.find((c) => c.code === 'K001').id);
  assert.equal(data.runs[0].steps[0].agentSteps.at(-1).action, 'deliver');
  assert.equal(data.runs[0].steps[0].agentSteps.length, 6);
  assert.equal(data.runs[0].steps[0].attempts, 1);
  assert.equal(data.runs[0].steps[0].sysReadChars, failed.sysReadChars);
  console.log('PASS 授权根与逐岗预览，二次查库、目录浏览、搜索、精读、问答，刷新后多选续跑并自动收录。');

  stage = '岗位单页和交接包';
  await nav('runs');
  await L('#content [data-do=run][data-key="' + job.id + '"]').first().click();
  await modal.waitFor();
  await modal.locator('[data-step="W-001"] > summary').click();
  assert((await modal.locator('[data-step="W-001"] .step-model').textContent()).includes('思考 18 tokens'));
  assert((await modal.locator('[data-step="W-001"] .agent-trail').textContent()).includes('思考 3 tokens'));
  assert((await modal.locator('[data-step="W-001"]').textContent()).includes('同时记录峰值'));
  const [html] = await Promise.all([
    p.waitForEvent('download'),
    modal.locator('.task-block').last().locator('[data-do=jobPage]').click(),
  ]);
  const raw = fs.readFileSync(await html.path(), 'utf8');
  assert(!sensitive(raw) && !raw.includes('RTEST out') && !raw.includes(cfg.materials));
  const offline = await browser.newContext({ offline: true, viewport: { width: 1280, height: 860 } });
  await offline.route('**/*', (r) => { errors.push('离线页外部请求'); return r.abort(); });
  const doc = await offline.newPage();
  await doc.setContent(raw);
  await doc.locator('.cr-audit').waitFor();
  assert.equal(await doc.locator('.cr-audit tbody tr').count(), 3);
  const published = await doc.locator('.cr-audit tbody tr').allTextContents();
  assert(published[0].includes('仅列目录 · 3 项'));
  assert(published[1].includes('已返回命中摘要') && published[1].includes('R1/top.scs'));
  assert(published[2].includes('R1/top.scs') && published[2].includes('2–2'));
  assert(!raw.includes('parse.py') && !raw.includes('skip.log'));
  assert.equal(await doc.locator('[data-review=approve]').count(), 0);
  await offline.close();
  await close();
  const [zip] = await Promise.all([p.waitForEvent('download'), L('#export').click()]);
  await zip.saveAs(path.join(cfg.out, 'handoff.zip'));
  await Promise.all(checks);
  assert.equal(requests.filter((x) => x === 'answerChoice').length, 1);
  assert.equal(requests.filter((x) => x === 'work').length, 1);
  assert.equal(requests.filter((x) => x === 'dispatch').length, 1);
  assert.deepEqual(errors, []);
  await ctx.close();
  console.log('PASS 逐步用量与答复可查，断网打开岗位交付网页核对 3 条读取回执，交接包下载成功。');
}

(async () => {
  const browser = await pw.chromium.launch({ channel: 'chrome', headless: true });
  try {
    console.log('Chrome ' + browser.version() + ' · 隔离 V1.1 验收');
    await test(browser);
  } finally {
    await browser.close();
  }
})().catch((err) => {
  const text = String(err.stack || err);
  console.error(stage, sensitive(text) ? '已隐藏敏感诊断' : text.replace(/https?:\/\/[^\s"']+/g, '[临时入口]'));
  process.exitCode = 1;
});
