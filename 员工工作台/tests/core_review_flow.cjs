'use strict';
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict');
const { pathToFileURL } = require('node:url');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const geo = {
  schema: 'aw.design.geometry.v1',
  title: '隔离合成图纸',
  unit: 'µm',
  schematic: {
    unit: '图面单位',
    bbox: [0, 0, 110, 54],
    instances: [
      {
        id: 'R1',
        name: 'R1',
        master: 'R',
        bbox: [24, 14, 77, 38],
        params: { res: '1.5 kΩ', w: '0.75 μm' },
        pins: [
          { name: 'P', net: 'IN', x: 24, y: 26 },
          { name: 'N', net: 'OUT', x: 77, y: 26 },
        ],
        shapes: [
          {
            id: 'body',
            layer: 'symbol',
            type: 'line',
            points: [
              [24, 26],
              [32, 26],
              [36, 29],
              [42, 23],
              [48, 29],
              [54, 23],
              [60, 29],
              [66, 23],
              [70, 26],
              [77, 26],
            ],
          },
        ],
      },
    ],
    shapes: [
      {
        type: 'path',
        id: 'i',
        layer: 'wire',
        net: 'IN',
        points: [
          [4, 26],
          [24, 26],
        ],
      },
      {
        type: 'path',
        id: 'o',
        layer: 'wire',
        net: 'OUT',
        points: [
          [77, 26],
          [103, 26],
        ],
      },
      { type: 'label', id: 'txt', text: 'R1  1.5 kΩ', at: [44, 36], layer: 'annotation' },
    ],
  },
  layout: {
    bbox: [0, 0, 60, 40],
    shapes: [{ id: 'm1', type: 'rect', bbox: [5, 9, 46, 20], net: 'IN', layer: 'M1', purpose: 'drawing' }],
  },
};
const csv = Buffer.from(
  'time [us],VOUT [V],ILOAD [mA]\r\n0,0,0\r\n0.4,0.72,1\r\n1.3,1.46,20\r\n4.0,1.22,25\r\n10,1.20,25\r\n',
);
const named = (name, mimeType, buffer) => ({ name, mimeType, buffer });
const snippet = '隔离合成用例。输入电阻由 1.2 kΩ 调整为 1.5 kΩ，波形仅验证展示能力。';
const read = JSON.parse(fs.readFileSync(0, 'utf8'));
const { origin, one, out } = read;
let step = 'login';
(async () => {
  const browser = await pw.chromium.launch({ channel: 'chrome', headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1540, height: 975 }, acceptDownloads: true });
  const errors = [],
    outside = [];
  await ctx.route('**/*', (r) => {
    const url = r.request().url();
    if (!url.startsWith(origin + '/') && !url.startsWith('file://') && !url.startsWith('blob:')) {
      outside.push(true);
      return r.abort();
    }
    return r.continue();
  });
  const page = await ctx.newPage();
  page.setDefaultTimeout(4500);
  const shot = async (name, p = page) => {
    if (process.env.CHECKOUT) await p.screenshot({ path: path.join(process.env.CHECKOUT, name + '.png') });
  };
  function bind(p) {
    p.on('pageerror', (e) => {
      errors.push(e.name);
      console.log('page error', e.name);
    });
    p.on('response', async (r) => {
      if (r.status() >= 400 && !r.url().includes('favicon'))
        console.log('HTTP', r.status(), (await r.json().catch(() => ({}))).error?.slice(0, 110));
    });
    p.on('dialog', (d) => d.accept());
  }
  bind(page);
  const loc = (s) => page.locator(s).first();
  const fill = async (o, name, text) =>
    o
      .locator('[name=' + name + ']')
      .first()
      .fill(text);
  const click = (s) => loc(s).click();
  const act = (name, key = '') => click('[data-do="' + name + '"]' + (key ? '[data-key="' + key + '"]' : ''));
  const review = (k) => click('[data-review="' + k + '"]');
  const exists = (s) => loc(s).waitFor();
  const record = (t) => {
    step = t;
    console.log(t);
  };
  const panel = loc('#panelForm');
  const confirm = () => click('#confirmAction');
  const addNote = async (txt) => {
    await loc('.cr-note').fill(txt);
    await loc('.cr-consent').check();
  };
  const reapply = async (note, keep = true) => {
    await review('revise');
    await exists('#panel[open]');
    await fill(panel, 'summary', note);
    if (keep) await loc('[name=keepDrawings]').check();
    await loc('[name=attested]').check();
    await confirm();
    await page.locator('#panel[open]').waitFor({ state: 'hidden' });
  };
  try {
    await page.goto(origin + '/entry#' + one, { waitUntil: 'commit' });
    await page.waitForURL(origin + '/');
    await exists('#firstProject');
    await shot('start');
    record('create');
    await fill(loc('#firstProject'), 'name', '采样支路 · 隔离测试');
    await fill(loc('#firstProject'), 'goal', '明确取舍依据和测试工况，仅用合成数据，验证审阅功能。');
    await click('#firstProject button');
    await exists('#captureText');
    await shot('board');
    await act('nav', 'review');
    assert(await loc('[data-do=cleanupOrphans]').isDisabled());
    await act('newReview');
    record('propose + geometry + wave');
    await fill(panel, 'subject', '采样电阻');
    await fill(panel, 'title', '采样支路 · 阻值优化');
    await fill(panel, 'summary', snippet);
    await act('addRow', 'changes');
    const change = loc('[data-row=changes]');
    for (const [k, v] of Object.entries({
      name: 'R1 阻值',
      before: '1.2',
      after: '1.5',
      unit: 'kΩ',
      why: '核对前级负载',
    }))
      await fill(change, k, v);
    await act('addRow', 'checks');
    const check = loc('[data-row=checks]');
    await fill(check, 'name', '恢复时间');
    await check.locator('select').selectOption('failed');
    await fill(check, 'detail', '缺少量测条件');
    await loc('[name=geometryFile]').setInputFiles(
      named('fixture.json', 'application/json', Buffer.from(JSON.stringify(geo))),
    );
    await loc('[name=waveFile]').setInputFiles(named('scope.csv', 'text/csv', csv));
    await loc('[name=attested]').check();
    await shot('edit');
    await confirm();
    await exists('.cr-root');
    await exists('.cr-note');
    assert((await loc('.cr-root').innerText()).includes('候选 V1'));
    assert((await loc('.cr-root').innerText()).includes('VOUT'));
    const ruler = async (tab, unit) => {
      const canvas = tab.locator('.dv-canvas');
      const overlay = tab.locator('.dv-measure');
      await tab.locator('[data-dv-action=measure]').click();
      await canvas.click({ position: { x: 100, y: 110 } });
      await canvas.hover({ position: { x: 210, y: 130 } });
      await overlay.filter({ hasText: '点击终点固定 · Esc 清除' }).waitFor();
      await tab.keyboard.press('Escape');
      assert.match(await overlay.innerText(), /点击起点与终点 · Esc 退出/);
      assert.equal(await overlay.locator('.dv-distance').count(), 0);
      await canvas.click({ position: { x: 147, y: 160 } });
      assert.match(await overlay.innerText(), /点击终点 · Esc 清除/);
      await canvas.click({ position: { x: 276, y: 96 } });
      await overlay.filter({ hasText: '再点起点重测 · Esc 退出' }).waitFor();
      assert.equal(await overlay.locator('.dv-distance').count(), 4);
      assert((await overlay.innerText()).includes(unit));
      await tab.keyboard.press('Escape');
      assert(await overlay.isHidden());
    };
    await ruler(page, '图面单位');
    assert.equal(await loc('.cr-note').inputValue(), '');
    await click('[data-dv-action=pinmap]');
    await click('.dv-pinmap [data-dv-action=netPin]');
    await review('annotate');
    assert((await loc('.cr-note').inputValue()).includes('网名连线'));
    await click('[data-dv-action=schematic]');
    await addNote('请补充量测定义，再核负载恢复。');
    assert(await loc('[data-review=approve]').isDisabled());
    await shot('proposed');
    await review('return');
    await exists('.tile[data-review]');
    await shot('returned');
    record('return + resubmit + stale rejection');
    await act('reviewOpen');
    await review('useFeedback');
    assert.match(await loc('.cr-note').inputValue(),/补充量测定义/);
    await reapply(snippet + ' 已注明负载。');
    await page
      .getByText(/材料 r2 ·/)
      .first()
      .waitFor();
    const p2 = await ctx.newPage();
    p2.setDefaultTimeout(4600);
    bind(p2);
    await p2.goto(origin + '/');
    await p2.locator('[data-do=nav][data-key=review]').click();
    await p2.locator('.tile [data-do=reviewOpen]').first().click();
    await p2.locator('.cr-note').fill('待确认的旧版本意见');
    await p2.locator('.cr-consent').check();
    await page.bringToFront();
    await review('revise');
    await fill(panel, 'summary', snippet + ' 已标注量测窗口，记录为待复验。');
    await check.locator('select').selectOption('unverified');
    await fill(check, 'detail', '0–10 μs 为演示范围。实际负载条件待补。');
    await loc('[name=keepDrawings]').check();
    await loc('[name=attested]').check();
    await confirm();
    await page
      .getByText(/材料 r3 ·/)
      .first()
      .waitFor();
    await p2.locator('[data-review=return]').click();
    await p2.locator('.cr-status[data-tone=danger]').waitFor();
    await p2.close();
    await addNote('接收材料，量测窗口仍待核实。');
    assert(await loc('[data-review=approve]').isDisabled());
    await loc('.cr-ack').check();
    assert(await loc('[data-review=approve]').isEnabled());
    await shot('review');
    await review('approve');
    await exists('.tile[data-review]');
    assert((await loc('#content').innerText()).includes('当前接收版'));
    record('approved r3 + decision cards + offline download');
    await act('reviewOpen');
    const promise = page.waitForEvent('download');
    await review('download');
    const dl = await promise;
    const dst = path.join(out, 'accepted.html');
    await dl.saveAs(dst);
    const offline = await ctx.newPage();
    bind(offline);
    await offline.goto(pathToFileURL(dst).href);
    assert((await offline.locator('.cr-root').innerText()).includes('接收材料，量测窗口'));
    assert.equal(await offline.locator('[data-review=approve]').count(), 0);
    await offline.locator('[data-dv-action=layout]').click();
    await ruler(offline, 'µm');
    assert.equal(await offline.locator('[data-review=approve],[data-review=return]').count(), 0);
    await offline.close();
    await loc('.cr-note').fill('比较低功耗档的响应时间，并给出采样窗口。');
    await review('continue');
    await exists('#flowForm');
    assert((await loc('[name=task]').inputValue()).includes('低功耗档'));
    assert.match(await loc('[name=basis]').inputValue(), /approved$/);
    await click('#preview');
    await exists('#panel[open]');
    assert((await loc('#panelForm').textContent()).includes('VOUT'));
    await act('close');
    await shot('flow');
    await act('nav', 'memory');
    await exists('.tile[data-card]');
    assert.equal(await page.locator('.tile[data-card]').count(), 2);
    await shot('library');
    await act('nav', 'review');
    record('new milestone + exact previous material');
    await act('reviewOpen');
    await review('revise');
    assert.deepEqual(
      await change.locator('input').evaluateAll((fields) => fields.map((v) => v.value)),
      ['R1 阻值', '1.5', '1.5', 'kΩ', ''],
    );
    assert.equal(await check.locator('select').inputValue(), 'unverified');
    await fill(change, 'after', '1.8');
    await fill(change, 'why', '复核余量');
    await fill(panel, 'title', '采样支路 · 补充量测条件');
    await fill(panel, 'summary', '第二个独立材料节点，仍属合成样例。');
    await fill(check, 'detail', '仅留档测试，未接入仿真');
    await loc('[name=keepDrawings]').check();
    await loc('[name=attested]').check();
    await confirm();
    await exists('.cr-consent');
    await exists('.cr-diff');
    assert((await loc('.cr-diff').innerText()).includes('V1'));
    const row = page.locator('.cr-diff tr').filter({ hasText: '申报参数' });
    assert.deepEqual(await row.locator('td').allTextContents(), ['申报参数', 'R1 阻值', '1.5', '1.8', 'kΩ']);
    await review('diffItem');
    assert((await loc('.cr-note').inputValue()).includes('V1'));
    await addNote('接收第二个合成节点。');
    await loc('.cr-ack').check();
    await review('approve');
    await exists('.tile[data-review]');
    assert.equal(await page.locator('.tile[data-review]').count(), 2);
    await page.reload();
    await act('nav', 'review');
    await exists('.tile[data-review]');
    const text = await loc('#content').innerText();
    assert(text.includes('历史节点') && text.includes('当前接收版'));
    await shot('milestones');
    const exported = page.waitForEvent('download');
    await click('#export');
    const zip = await exported;
    assert(zip.suggestedFilename().endsWith('.zip'));
    await page.locator('.tile[data-review]').last().locator('[data-do=reviewOpen]').first().click();
    await review('restore');
    assert((await panel.innerText()).includes('提议恢复'));
    assert.equal(await page.locator('[data-row=changes]').count(), 0);
    assert((await panel.locator('[name=note]').inputValue()).includes('V1'));
    await act('close');
    await review('close');
    await exists('.tile[data-review]');
    await act('project');
    await fill(panel, 'name', '完全隔离的第二项目');
    await fill(panel, 'goal', '不能带出第一项目的资料或意见。');
    await confirm();
    await exists('#captureText');
    await act('nav', 'review');
    assert.equal(await page.locator('.tile[data-review]').count(), 0);
    await act('nav', 'memory');
    assert.equal(await page.locator('[data-card]').count(), 0);
    await loc('#project').selectOption({ label: '采样支路 · 隔离测试' });
    await exists('#captureText');
    await act('nav', 'review');
    await exists('.tile[data-review]');
    assert.equal(await page.locator('.tile[data-review]').count(), 2);
    record('orphan after failed proposal + controlled cleanup');
    assert(await loc('[data-do=cleanupOrphans]').isDisabled());
    await act('newReview');
    await fill(panel, 'subject', '采样电阻');
    await fill(panel, 'title', '合成重复提报');
    await fill(panel, 'summary', '不带现行基线，验证拒绝留版后孤立的摘要');
    await loc('[name=waveFile]').setInputFiles(
      named('orphan.csv', 'text/csv', Buffer.from('time [us],v [V]\n0,0\n1,2\n')),
    );
    await loc('[name=attested]').check();
    await confirm();
    await loc('#panelError').filter({ hasText: '基线' }).waitFor();
    await act('close');
    await act('refresh');
    await exists('#validationCache [data-do=cleanupOrphans]:enabled');
    assert.match(await loc('#validationCache').innerText(), /1 份未引用/);
    const cleanup = page.waitForResponse((r) => r.request().method() === 'POST' &&
      r.request().postDataJSON().action === 'cleanupOrphans');
    await act('cleanupOrphans');
    const cleaned = await (await cleanup).json();
    assert.equal(cleaned.cleaned, 1);
    assert(cleaned.releasedBytes > 0);
    await exists('#validationCache [data-do=cleanupOrphans]:disabled');
    assert.match(await loc('#validationCache').innerText(), /1 份摘要已保留/);
    assert.deepEqual(errors, []);
    assert.deepEqual(outside, []);
    record('PASS revision, feedback, stale, isolation, reload, no external requests');
  } catch (e) {
    const txt = await page
      .locator('body')
      .innerText()
      .catch(() => '');
    console.log('FAILED', step, txt.slice(-480), e.message.replaceAll(one, '').slice(0, 230));
    await shot('review-fail');
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error('aborted', e.name);
  process.exitCode = 1;
});
