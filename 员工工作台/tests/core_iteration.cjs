'use strict';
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
(async () => {
  const b = await pw.chromium.launch({ channel: process.env.AW_CHANNEL || 'chrome', headless: true });
  let stage = 'login';
  const p = await b.newPage({ acceptDownloads: true, viewport: { width: 1500, height: 950 } });
  let outside = 0,
    errors = 0;
  await p.route('**/*', (route) =>
    route
      .request()
      .url()
      .startsWith(cfg.origin + '/') || route.request().url().startsWith('blob:')
      ? route.continue()
      : (outside++, route.abort()),
  );
  p.on('pageerror', () => errors++);
  p.on('dialog', (d) => d.accept());
  p.setDefaultTimeout(6200);
  const L = (s) => p.locator(s).first(),
    click = (s) => L(s).click();
  const shot = async (label) => {
    if (process.env.CHECKOUT) await p.screenshot({ path: path.join(process.env.CHECKOUT, label + '.png') });
  };
  try {
    await p.goto(cfg.origin + '/entry#' + cfg.grant, { waitUntil: 'commit' });
    await click('[data-do=nav][data-key=review]');
    await click('.tile [data-do=reviewOpen]');
    await click('[data-review=useFeedback]');
    assert.equal(await L('.cr-note').inputValue(), cfg.feedback);
    await click('[data-review=continue]');
    stage = 'preview';
    assert.match(await L('[name=basis]').inputValue(), /returned$/);
    assert((await L('[name=task]').inputValue()).includes(cfg.feedback));
    await click('#preview');
    await L('#panelForm [name=allow]').waitFor();
    const text = await L('#panelForm').textContent();
    assert(text.includes('8.5'));
    assert(!text.includes('LOCAL_REFERENCE_SHAPE'));
    await L('[name=allow]').check();
    await click('#confirmAction');
    stage = 'dispatch';
    await L('#panelForm [data-do=jobReview]').waitFor({ state: 'attached', timeout: 16000 });
    await shot('iteration-jobs');
    await click('#panelForm [data-do=worker]');
    assert((await L('[data-step][open]').count()) > 0);
    await click('#panelForm [data-do=worker][data-key="W-005"]');
    assert.match(await L('#panelForm [data-step="W-005"] .calc-summary').textContent(), /支路电流合计.*绝对差 0/);
    const dl = p.waitForEvent('download');
    await click('#panelForm [data-step="W-005"] [data-do=jobPage]');
    const doc = await dl;
    const html = path.join(cfg.out, 'ref.html');
    await doc.saveAs(html);
    const payload = fs.readFileSync(html, 'utf8');
    assert(payload.includes('LOCAL_REFERENCE_SHAPE') && payload.includes('"basis"'));
    assert(!payload.includes('"coreContext"'));
    const original = await p.evaluate((html) => {
      const doc = new DOMParser().parseFromString(html, 'text/html');
      return JSON.parse(doc.getElementById('aw-material').textContent).checks;
    }, payload);
    stage = 'attach';
    await click('#panelForm [data-do=jobReview]');
    await L('[name=subject]').waitFor();
    assert.equal(await L('[name=subject]').inputValue(), '合成支路');
    assert(await L('[name=subject]').evaluate((el) => el.readOnly));
    const checks = p.locator('[data-row=checks]');
    assert.deepEqual(
      await checks.evaluateAll((rows) =>
        rows.map((row) => Object.fromEntries([...row.querySelectorAll('input,select')].map((e) => [e.name, e.value]))),
      ),
      original,
    );
    assert.equal(await checks.count(), 2);
    assert.equal(await checks.first().locator('[name=name]').inputValue(), '支路电流合计');
    assert.equal(await checks.first().locator('select').inputValue(), 'passed');
    assert.match(await checks.first().locator('[name=detail]').inputValue(), /绝对差 0.*mA/);
    assert.equal(await checks.last().locator('select').inputValue(), 'unverified');
    assert.match(await checks.last().locator('[name=detail]').inputValue(), /不代表实际工程验证/);
    await L('[name=keepDrawings]').check();
    await L('[name=attested]').check();
    await click('#confirmAction');
    await L('.cr-consent').waitFor();
    assert.match(await L('.cr-facts').innerText(), /W-005/);
    assert.match(await L('.cr-history').innerText(), /信号摆幅/);
    assert.match(await L('.cr-line').innerText(), /r2/);
    stage = 'receive';
    await L('.cr-note').fill('仅收录隔离分析与参考图，仍需复验。');
    await L('.cr-consent').check();
    await L('.cr-ack').check();
    await click('[data-review=approve]');
    await p.getByText('当前接收版', { exact: true }).first().waitFor();
    assert.equal(outside, 0);
    assert.equal(errors, 0);
    await shot('iteration-accepted');
    console.log(
      'PASS 退回意见自动带入，工作包只含摘要，网页含本机参考图，点击员工可查到对应步骤，r2 来源版本一致。',
    );
  } catch (e) {
    console.error(
      'FAIL',
      stage,
      e.name,
      (
        await L('#panelError')
          .textContent({ timeout: 300 })
          .catch(() => '')
      )?.slice(0, 120),
    );
    await shot('iteration-error');
    process.exitCode = 1;
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(e.name);
  process.exitCode = 1;
});
