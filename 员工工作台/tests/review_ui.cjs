/** All fixtures are synthetic. Test the online callbacks and the standalone document while offline. */
'use strict';
const assert = require('node:assert/strict'),
  path = require('node:path'),
  fs = require('node:fs');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const read = (name) => fs.readFileSync(path.join(__dirname, '..', name), 'utf8');
const css = read('design_view.css') + '\n' + read('core_review.css');
const script = read('design_view.js') + '\n;\n' + read('core_review.js');
assert(!/<\/script/i.test(script));
assert(!/<\/style/i.test(css));
const hash = 'a'.repeat(64);
const fixture = {
  id: 'D-' + '1'.repeat(32),
  projectId: 'P-' + '2'.repeat(32),
  rev: 3,
  title: '采样支路 · 接口调整',
  subject: '离线合成单元',
  state: 'proposed',
  sha: hash,
  sourceJob: 'W-003',
  sourceHash: 'c'.repeat(64),
  sourceRev: 2,
  sourceCurrent: true,
  baseHash: 'b'.repeat(64),
  at: '2026-02-08T10:00:00+08:00',
  updatedAt: '2026-02-08T12:00:00+08:00',
  materialOnly: true,
  engineeringApproved: false,
  summary: '本版列出采样支路的两项参数变化。复核条件由测试样本提供，未执行实际工程验证。',
  changes: [
    { name: '输入电阻', before: '1.2', after: '1.5', unit: 'kΩ', why: '核对输入负载' },
    { name: '输出电容', before: 0, after: 2, unit: 'pF', why: '复核响应时间' },
  ],
  parameters: { nf: '4' },
  checks: [
    { name: '参数来源', status: 'passed', detail: '仅核对合成样本的一致性。' },
    { name: '负载容差', status: 'unverified', detail: '待补充容差范围。' },
  ],
  feedback: [
    {
      rev: 2,
      sha: 'b'.repeat(64),
      decision: 'return',
      note: '请补充负载条件。',
      at: '2026-02-08T11:00:00+08:00',
    },
  ],
  geometry: {
    schema: 'aw.design.geometry.v1',
    title: '合成视图 · 只读',
    unit: 'µm',
    schematic: {
      unit: '图面单位',
      bbox: [0, 0, 110, 54],
      instances: [
        {
          id: 'r1',
          name: 'R1',
          master: 'fixtureResistor',
          orient: 'R0',
          bbox: [30, 14, 82, 38],
          pins: [
            { name: 'P', net: 'IN', x: null, y: null },
            { name: 'N', net: 'OUT', x: null, y: null },
          ],
          params: { description: '隔离示例', m: 2, l: '1.2u', w: '2u', fingers: 4 },
          shapes: [
            {
              id: 'body',
              type: 'line',
              layer: 'symbol',
              points: [
                [30, 26],
                [37, 26],
                [41, 32],
                [46, 20],
                [51, 32],
                [56, 20],
                [61, 32],
                [66, 20],
                [71, 32],
                [75, 26],
                [82, 26],
              ],
            },
          ],
        },
      ],
      shapes: [
        {
          id: 'in',
          type: 'path',
          points: [
            [4, 26],
            [30, 26],
          ],
          net: 'IN',
          layer: 'wire',
        },
        {
          id: 'out',
          type: 'path',
          points: [
            [82, 26],
            [105, 26],
          ],
          net: 'OUT',
          layer: 'wire',
        },
        { id: 'text', type: 'label', text: 'R1   1.5 kΩ', at: [45, 36], layer: 'annotation' },
      ],
      terminals: [
        { name: 'IN', net: 'IN', dir: 'input', pins: 1 },
        { name: 'OUT', net: 'OUT', dir: 'output', pins: 1 },
      ],
    },
    layout: {
      bbox: [0, 0, 60, 40],
      shapes: [{ id: 'a', type: 'rect', bbox: [5, 9, 47, 20], net: 'IN', layer: 77, purpose: 0 }],
      instances: [],
      terminals: [],
    },
    wave: {
      count: 2001,
      t: [0, 1e-9, 2e-9, 3e-9, 4e-9, 5e-9],
      series: [
        {
          name: 'VOUT',
          unit: 'V',
          values: [0, 0.2, 0.64, 0.82, 0.94, 0.99],
          min: 0,
          max: 0.99,
          atMin: 0,
          atMax: 5e-9,
          final: 0.99,
        },
        {
          name: 'ISENSE',
          unit: 'µA',
          values: [-0.4, 0.12, 0.65, 0.23, 0.13, 0.05],
          min: -0.4,
          max: 0.65,
          atMin: 0,
          atMax: 2e-9,
          final: 0.05,
        },
        {
          name: 'SPARSE',
          unit: 'V',
          values: [0, 0.2, 0.4, 0.5, 0.4, 0.3],
          min: 0,
          max: 0.98,
          atMin: 0,
          atMax: 3.2e-9,
          final: 0.3,
        },
      ],
    },
  },
};
const base = structuredClone(fixture);
Object.assign(base, { id: 'D-' + '3'.repeat(32), major: 1, state: 'approved', sha: fixture.baseHash });
base.geometry.schematic.instances[0].params.w = '1u';
base.geometry.layout.shapes[0].bbox = [3, 9, 45, 20];
// The signal order and time grid deliberately differ between the snapshots.
base.geometry.wave = {
  unit: 's',
  t: [0, 2e-9, 4e-9, 5e-9],
  series: [
    { name: 'ISENSE', unit: 'µA', values: [0, 2.6, 0.33, 0.16] },
    { name: 'VOUT', unit: 'V', values: [0, 0.9, 0.7, 0.8], max: 0.9, atMax: 2e-9, final: 0.8 },
  ],
};
const current = {
  ...fixture, major: 2,
  comparison: {
    baseSha: base.sha, baseId: base.id, baseMajor: 1, changed: 5,
    rows: [
      { group: '原理图参数', name: 'r1 · W', before: '1u', after: '2u' },
      { group: '版图图形', name: 'a · 边界 bbox', before: '[3,9,45,20]', after: '[5,9,47,20]', unit: 'µm' },
      { group: '波形', name: 'VOUT · 最大值', before: '0.9', after: '0.99', unit: 'V' },
      { group: '波形', name: 'ISENSE · 末值', before: '0.16', after: '0.05', unit: 'µA' },
      { group: '核验记录', name: '来源 · 说明', before: '<img src=x>', after: 'A'.repeat(160) },
    ],
  },
};
const sampleColor = (canvas) => canvas.evaluate((el) => el.getContext('2d').getImageData(0, 0, 1, 1).data[0]);
const longText = '说明与复核依据'.repeat(100);
const feedback = Array.from({ length: 10 }, (_, i) => ({
  ...fixture.feedback[0], rev: i + 1, note: String(i) + '核'.repeat(2499),
}));
async function checkClamp(page, selector, full, lines) {
  const content = page.locator(selector), toggle = page.locator(selector + ' + button.cr-expand');
  const clipped = () => content.evaluate((el) => el.scrollHeight > el.clientHeight + 1);
  assert.equal(await content.innerText(), full);
  assert.equal(await content.evaluate((el) => getComputedStyle(el).webkitLineClamp), String(lines), selector);
  assert(await clipped(), selector);
  assert.equal(await toggle.getAttribute('type'), 'button');
  assert.equal(await toggle.getAttribute('data-review'), null);
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(await toggle.innerText(), '展开全文');
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(await toggle.innerText(), '收起');
  assert.equal(await content.innerText(), full);
  assert(await content.evaluate((el) => el.clientHeight > 0 && el.scrollHeight <= el.clientHeight + 1), selector);
  await toggle.click();
  assert(await clipped(), selector);
}
async function run(browser) {
  const ctx = await browser.newContext({
    offline: true,
    viewport: { width: 1520, height: 965 },
    locale: 'zh-CN',
  });
  const errors = [];
  await ctx.route('**/*', (route) => {
    errors.push('unexpected external request');
    return route.abort();
  });
  ctx.on('page', (p) => p.on('pageerror', (e) => errors.push(e.message)));
  const page = await ctx.newPage();
  page.setDefaultTimeout(3400);
  await page.setContent(
    '<html lang="zh-CN"><body style="background:#081522"><main style="width:1450px" id="test"></main></body></html>',
  );
  await page.addStyleTag({ content: css });
  await page.addScriptTag({ content: script });
  const L = (css) => page.locator(css);
  const act = (key) => L('[data-review="' + key + '"]');
  const dv = (key) => L('[data-dv-action="' + key + '"]');
  const wait = () =>
    page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  const capture = async (name) => {
    if (process.env.AW_REVIEW_SHOT === name)
      console.log('SCREEN ' + (await page.screenshot({ scale: 'css' })).toString('base64'));
  };
  const render = async (overrides = {}, actionMode = 'full') => {
    await page.evaluate(
      ({ d, actionMode }) => {
        window.notes = [];
        const actions =
          actionMode === 'full'
            ? {
                current: true,
                close: () => window.notes.push('close'),
                download: () => window.notes.push('download'),
                revise: (item) => window.notes.push('revise ' + item.rev),
                continueWith: (note, item) => window.notes.push('continue ' + item.rev + ' ' + note),
                decide: (packet) => window.notes.push(packet),
              }
            : actionMode === 'error'
              ? {
                  current: true,
                  decide: () => {
                    throw Error('版本已变化，请核对。');
                  },
                }
              : {};
        window.review = CoreReview.open(document.querySelector('#test'), d, actions);
        window.scrollTo(0, 0);
      },
      { d: { ...fixture, ...overrides }, actionMode },
    );
    await wait();
  };
  const notes = () => page.evaluate(() => window.notes);
  const size = async (width) => {
    await page.evaluate((w) => (document.querySelector('#test').style.width = w + 'px'), width);
    await wait();
    const over = await page.evaluate(() =>
      [...document.querySelectorAll('#test,.cr-root,.cr-header,.cr-badge,.cr-card,.cr-main,.cr-rail,.dv-panel,.dv-root,' +
        '.ci-root,.ci-head,.ci-detail,.ci-pair,.ci-pane,.ci-plot,.ci-stat,.ci-values,.ci-foot,.ci-drawer')]
        .filter((e) => e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)
        .map((e) => [e.className, e.scrollWidth, e.clientWidth]),
    );
    assert.deepEqual(over, [], width + 'px overflow ' + JSON.stringify(over));
  };
  const confirm = async (note) => {
    await L('.cr-note').fill(note);
    await L('.cr-consent').check();
  };
  const workspace = async (width, railWidth) => {
    await size(width);
    const [main, rail] = await L('.cr-main, .cr-rail').evaluateAll((els) =>
      els.map((el) => el.getBoundingClientRect().toJSON()));
    if (width <= 1010) assert(main.left === rail.left && main.bottom <= rail.top, 'single column at ' + width);
    else assert(rail.left - main.right === 16 && Math.round(rail.width) === railWidth, 'split at ' + width);
  };
  await render();
  assert.equal(await L('.cr-checkRow').count(), 2);
  assert.equal(await L('.cr-table tbody tr').count(), 3);
  assert.match(await L('.cr-history').innerText(), /补充负载/);
  assert.match(await L('.cr-facts').innerText(), /W-003/);
  assert.match(await L('.dv-extent').innerText(), /图面单位/);
  assert.equal(await L('.cr-expand:visible').count(), 0, 'short text needs no toggle');
  await workspace(1010);
  await workspace(1150, 368);
  await workspace(1450, 420);
  assert(await act('approve').isDisabled());
  await dv('topology').click();
  await L('[data-dv-action=junction][data-dv-port=P]').click();
  await size(750);
  assert(await act('quickNote').isEnabled());
  await size(1450);
  await act('annotate').click();
  assert.match(await L('.cr-note').inputValue(), /连接表.*r1.*引脚 P.*网络 IN/);
  await L('.cr-consent').check();
  await L('.cr-ack').check();
  assert(await act('approve').isDisabled(), 'a locator alone is not a review');
  await L('.dv-attributes .dv-btn').first().click();
  await act('annotate').click();
  assert.match(await L('.cr-note').inputValue(), /原理图.*r1.*参数 w/);
  assert.match(await L('.cr-note').inputValue(), /主单元 fixtureResistor/);
  assert(!(await L('.cr-consent').isChecked()));
  const originalNote = await L('.cr-note').inputValue();
  assert.equal(await L('.cr-decision .cr-count').innerText(), '当前 ' + originalNote.length + ' / 上限 4000');
  const drawing = L('.dv-canvas');
  await dv('measure').click();
  await drawing.click({ position: { x: 120, y: 80 } });
  await drawing.click({ position: { x: 250, y: 210 } });
  await L('.dv-measure').filter({ hasText: '曼哈顿' }).waitFor();
  assert.match(await L('.dv-measure').innerText(), /图面单位/);
  assert.equal(await L('.cr-note').inputValue(), originalNote);
  assert.deepEqual(await notes(), []);
  assert(await act('approve').isDisabled());
  await drawing.press('Escape');
  assert(await L('.dv-measure').isHidden());
  await dv('layout').click();
  assert(await act('annotate').isHidden(), 'old schematic locator remained after switching views');
  assert.match(await L('.dv-extent').innerText(), /µm/);
  await L('.dv-search').fill('a');
  await L('.dv-items [data-dv-action=locate]').first().click();
  await act('annotate').click();
  assert.match(await L('.cr-note').inputValue(), /版图.*ID a.*网络 IN.*层 77.*用途 0/);
  await dv('schematic').click();
  assert(await act('annotate').isHidden(), 'old layout locator remained after switching views');
  await dv('topology').click();
  await L('.dv-netHeader [data-dv-network=IN]').click();
  assert.match(await L('.cr-target .cr-focus').innerText(), /连接表.*网络 IN/);
  await size(750);
  assert(await act('quickNote').isVisible());
  await act('quickNote').click();
  assert.match(await L('.cr-note').inputValue(), /连接表 · 网络 IN/);
  await size(1450);
  await dv('schematic').click();
  await page.evaluate(() => scrollTo(0, 0));
  await capture('desktop');

  await L('.cr-select').selectOption('1');
  assert.match(await act('max').innerText(), /0\.65 µA[\s\S]*2e-9 s/);
  await act('max').click();
  assert.equal(await L('.cr-range').inputValue(), '2');
  await act('waveIn').click();
  assert(await act('waveFit').isEnabled());
  await L('.cr-range').press('ArrowRight');
  assert.equal(await L('.cr-range').inputValue(), '3');
  await act('waveFit').click();
  await act('sample').click();
  assert.match(await L('.cr-note').inputValue(), /ISENSE.*3e-9 s.*0\.23/);
  await L('.cr-select').selectOption('2');
  assert(await act('max').isDisabled(), 'must not invent a missing sample');
  assert.match(await act('max').innerText(), /3\.2e-9 s/);
  for (const width of [1450, 1150, 1010, 750, 500, 320]) {
    await size(width);
    if (width === 750 || width === 320) {
      await page.evaluate(() => scrollTo(0, 0));
      await capture('w' + width);
    }
  }
  await size(1450);
  await confirm('请复核该版负载。');
  assert(await act('approve').isDisabled());
  await L('.cr-ack').check();
  assert(await act('approve').isEnabled());
  await act('approve').evaluate((b) => {
    b.click();
    b.click();
  });
  assert.deepEqual(await notes(), [
    { decision: 'approve', note: '请复核该版负载。', confirmed: true, ackUnknown: true },
  ]);
  await render({ checks: [{ name: '测试', status: 'failed', detail: '需修订' }] });
  await confirm('此项失败，请修订。');
  assert(await act('approve').isDisabled());
  assert(await act('return').isEnabled());
  await act('return').click();
  assert.deepEqual(await notes(), [
    { decision: 'return', note: '此项失败，请修订。', confirmed: true, ackUnknown: false },
  ]);
  await render({ sourceCurrent: false });
  await confirm('检查过期版本');
  await L('.cr-ack').check();
  assert((await act('approve').isDisabled()) && (await act('continue').isDisabled()));
  assert(await act('return').isEnabled(), 'an already invalid source may still be returned after reopening');
  // A change during review invalidates the open copy, even if an older list arrives later.
  for (const delta of [{ rev: 4 }, { sha: base.sha }, { state: 'approved' }, { isCurrent: true },
    { sourceCurrent: false }, null]) {
    await render({ geometry: null });
    await confirm('保留意见');
    await L('.cr-ack').check();
    await page.evaluate(({ sourceCurrent, ...item }) => review.refreshMaterial({ items: [item] }), fixture);
    assert(await act('approve').isEnabled(), 'the summary may omit sourceCurrent');
    await page.evaluate(({ item, delta }) => {
      review.refreshMaterial({ items: delta ? [{ ...item, ...delta }] : [] });
      review.refreshMaterial({ items: [item] });
    }, { item: fixture, delta });
    assert.match(await L('.cr-alert[role=alert]').innerText(), /材料已更新或来源已变化/);
    assert.equal(await L('.cr-note').inputValue(), '保留意见');
    assert(await page.evaluate(() => review.hasDraft()));
    await confirm('保留意见，补充反馈');
    await L('.cr-ack').check();
    for (const name of ['approve', 'return', 'continue']) {
      assert(await act(name).isDisabled());
      await act(name).evaluate((b) => b.onclick());
    }
    assert.deepEqual(await notes(), []);
  }
  await page.evaluate((item) => {
    window.notes = [];
    window.review = CoreReview.open(document.querySelector('#test'), item, {
      canShare: true,
      decide(packet) {
        notes.push(packet);
        return new Promise((resolve) => { window.finishDecision = resolve; });
      },
    });
  }, current);
  await confirm('本版可接收');
  await L('.cr-ack').check();
  await L('.cr-share').check();
  await act('approve').click();
  for (const stage of ['pending', 'finished']) {
    if (stage === 'finished') {
      await page.evaluate(() => finishDecision());
      await L('.cr-status[data-tone=success]').waitFor();
    }
    for (const selector of ['.cr-note', '.cr-share', '.cr-consent', '.cr-ack'])
      assert(await L(selector).isDisabled(), stage + ' ' + selector);
    for (const name of ['changeItem', 'diffItem', 'sample', 'return', 'approve']) {
      assert(await act(name).first().isDisabled(), stage + ' ' + name);
      await act(name).first().evaluate((b) => b.onclick());
    }
    assert.equal(await L('.cr-note').inputValue(), '本版可接收');
    assert(await L('.cr-share').isChecked());
    assert.deepEqual(await notes(), [
      { decision: 'approve', note: '本版可接收', confirmed: true, ackUnknown: true, shared: true },
    ]);
  }
  console.log('PASS live revision, hash, state, currency and source invalidation preserve drafts and lock decisions.');
  await render({ checks: [] }, 'error');
  await confirm('重新核对');
  await L('.cr-ack').check();
  await act('approve').click();
  await L('.cr-status').filter({ hasText: '版本已变化' }).waitFor();
  assert.equal(await L('.cr-note').inputValue(), '重新核对');
  assert(await act('approve').isEnabled());
  await render({ state: 'returned', geometry: null });
  assert.equal(await act('approve').count(), 0);
  assert.equal(await L('.cr-drawing').count(), 0);
  await L('.cr-note').fill('整理修改意见');
  await act('continue').click();
  page.once('dialog',d=>d.dismiss());
  await act('revise').click();
  assert.deepEqual(await notes(), ['continue 3 整理修改意见']);
  page.once('dialog',d=>d.accept());
  await act('revise').click();
  await act('download').click();
  page.once('dialog',d=>d.accept());
  await act('close').click();
  assert.deepEqual(await notes(), ['continue 3 整理修改意见', 'revise 3', 'download', 'close']);
  // The current ruler can be discarded without losing anchors already attached to the demand.
  await page.evaluate((d) => {
    window.notes = [];
    window.review = CoreReview.open(document.querySelector('#test'), d, {
      anchor: { mode: 'parameters', parameter: 'nf', label: 'A'.repeat(380) },
      fromDomains: [{ id: 'layout', label: '版图' }, { id: 'verification', label: '验证' }],
      ask(fields) {
        notes.push(fields);
        return new Promise((resolve) => { window.finishDemand = resolve; });
      },
      close: () => window.notes.push('close'),
    });
  }, {
    ...fixture, state: 'approved', domain: 'circuit', origin: 'peer', ownerName: 'Contributor'.repeat(4),
    parameters: null,
    changes: Array.from({ length: 6 }, (_, i) => ({
      name: i ? '参数 ' + i : 'nf', before: '1', after: '2'.repeat(120), why: longText,
    })),
  });
  await wait();
  assert(await L('.cr-position').evaluate((row) => row.getBoundingClientRect().top < innerHeight));
  assert.equal(await L('.cr-changes tr.cr-position > td').count(), 5);
  await checkClamp(page, '.cr-position td:nth-child(5) .cr-clamp', longText, 3);
  await workspace(1010);
  await workspace(1011, 310);
  await workspace(1150, 390);
  for (const width of [590, 390, 320]) await size(width);
  await workspace(1450, 520);
  const dirty = () => page.evaluate(() => window.review.hasDraft());
  const ruler = L('.dv-canvas');
  const start = { position: { x: 110, y: 90 } }, end = { position: { x: 210, y: 125 } };
  await dv('measure').click();
  await ruler.click(start);
  await ruler.click(end);
  assert(await act('annotate').isEnabled());
  await act('annotate').click();
  assert(await dirty());
  await ruler.click(start);
  assert(await act('annotate').isDisabled());
  assert.equal(await L('.cr-anchorRow').count(), 1);
  await ruler.click(end);
  await ruler.press('Escape');
  assert(await act('annotate').isDisabled());
  await act('removeAnchor').click();
  assert(!await dirty());
  const title = L('.cr-demandForm [name=title]');
  await title.fill('核对参数');
  assert.equal(await L('.cr-demandField .cr-count').innerText(), '当前 4 / 上限 160');
  await title.fill('');
  await act('changeItem').evaluateAll((buttons) => buttons.forEach((b) => b.click()));
  assert(await L('.cr-anchors').evaluate((el) => el.scrollHeight > el.clientHeight && el.clientHeight <= 216));
  await size(320);
  assert.equal(await act('removeAnchor').count(), 6);
  assert(await L('.cr-anchorRow').evaluateAll((rows) => rows.every((row) => {
    const label = row.querySelector('span'), remove = row.querySelector('button').getBoundingClientRect();
    return getComputedStyle(label).webkitLineClamp === '2' && label.scrollHeight > label.clientHeight &&
      remove.left >= label.getBoundingClientRect().right && remove.right <= row.getBoundingClientRect().right;
  })));
  for (let i = 0; i < 6; i++) await act('removeAnchor').first().click();
  assert(!await dirty());
  await size(1450);
  await dv('measure').click();
  await ruler.click(start);
  await ruler.click(end);
  await dv('measure').click();
  assert(await act('quickNote').isDisabled());
  const priority = L('.cr-demandForm [name=priority]'), body = L('.cr-demandForm [name=body]');
  await priority.selectOption('urgent');
  await body.fill('草稿');
  await body.fill('');
  assert(await dirty());
  await priority.selectOption('normal');
  assert(!await dirty());
  await act('close').click();
  assert.deepEqual(await notes(), ['close'], 'cleared fields and anchors must not trigger a discard prompt');
  await title.fill('复测负载');
  await body.fill('保留既有定位');
  await act('changeItem').first().click();
  // The offline about:blank fixture is not a secure context.
  await page.evaluate(() => { crypto.randomUUID ??= () => 'fixture-request'; });
  await act('sendDemand').click();
  assert(await L('.cr-demandForm').evaluate((form) => form.inert));
  assert(await act('removeAnchor').isDisabled());
  await act('removeAnchor').evaluate((b) => b.onclick());
  await act('changeItem').nth(1).evaluate((b) => b.onclick());
  await act('sample').evaluate((b) => b.onclick());
  await act('max').evaluate((b) => b.onclick());
  await L('.cr-demandForm').evaluate((form) => form.requestSubmit());
  assert.equal(await L('.cr-anchorRow').count(), 1);
  assert.match(await L('.cr-anchorRow').innerText(), /nf/);
  assert.equal((await notes()).length, 2);
  assert.equal((await notes())[1].anchors[0].parameter, 'nf');
  await page.evaluate(() => finishDemand({ ok: false, error: '请重新确认' }));
  await L('.cr-status').filter({ hasText: '请重新确认' }).waitFor();
  assert(!await L('.cr-demandForm').evaluate((form) => form.inert));
  assert.equal(await body.inputValue(), '保留既有定位');
  await act('removeAnchor').click();
  assert.equal(await L('.cr-anchorRow').count(), 0);
  await act('changeItem').nth(1).click();
  await act('sendDemand').click();
  await page.evaluate(() => finishDemand({ ok: true }));
  await L('.cr-status[data-tone=success]').waitFor();
  assert(await L('.cr-demandForm').evaluate((form) => form.inert));
  assert(await act('removeAnchor').isDisabled());
  assert(!await dirty());
  assert(await act('close').isEnabled());
  console.log('PASS demand controls and locators stay locked during submission and after success, editable after failure.');
  // A failed waveform canvas is reached after the geometry viewer has installed its observer.
  const cleanup = await page.evaluate((d) => {
    const host = document.querySelector('#test'), proto = HTMLCanvasElement.prototype;
    const original = proto.getContext, Observer = window.ResizeObserver, observing = new Set(), results = [];
    window.review.destroy();
    try {
      window.ResizeObserver = class extends Observer {
        observe(el) { observing.add(this); super.observe(el); }
        disconnect() { observing.delete(this); super.disconnect(); }
      };
      for (const failed of ['dv-canvas', 'cr-trace']) {
        proto.getContext = function (...args) {
          return this.classList.contains(failed) ? null : original.apply(this, args);
        };
        try {
          CoreReview.open(host, d);
        } catch (error) {
          results.push([/Canvas 2D/.test(error.message), host.childElementCount, observing.size]);
        }
      }
    } finally {
      window.ResizeObserver = Observer;
      proto.getContext = original;
    }
    return results;
  }, fixture);
  assert.deepEqual(cleanup, [[true, 0, 0], [true, 0, 0]]);
  console.log('PASS demand draft reset, ruler invalidation, long badges, parameter anchor and failed mount disposal.');
  for (const state of ['approved', 'delivery', 'reference', 'sketch', 'sandbox']) {
    await render({ state, feedback, geometry: { wave: { t: [], series: [] } } }, 'none');
    assert.equal(await L('[data-review]').count(), 0);
    assert.equal(await L('canvas').count(), 0);
    assert.match(await L('.cr-wave').innerText(), /未绘制/);
  }
  const headerActions = () => L('.cr-header button').evaluateAll((buttons) => buttons.map((b) => b.dataset.review));
  await page.evaluate((d) => {
    window.notes = [];
    window.review = CoreReview.open(document.querySelector('#test'), d, {
      readOnly: true,
      close() {},
      download() {},
      forkSandbox: () => {
        notes.push(d.sha);
        return new Promise((resolve) => { window.finishFork = resolve; });
      },
    });
  }, { ...base, origin: 'peer', domain: 'circuit', ownerName: '电路负责人' });
  const fork = act('forkSandbox');
  assert.deepEqual(await headerActions(), ['download', 'close']);
  assert.equal(await L('.cr-rail .cr-card button[type=button][data-review=forkSandbox]').count(), 1);
  assert.match(await L('.cr-fork').innerText(), /回传负责人审批/);
  assert.equal(await act('revise').count(), 0);
  await size(320);
  await fork.click();
  assert(await fork.isDisabled());
  await fork.evaluate((button) => button.onclick());
  await page.evaluate(() => finishFork());
  assert(await fork.isEnabled());
  await page.evaluate(() => review.refreshMaterial({ items: [] }));
  assert(await fork.isDisabled());
  assert.deepEqual(await notes(), [base.sha]);
  await size(1450);
  await page.evaluate((d) => {
    window.review = CoreReview.open(document.querySelector('#test'), d, { readOnly: true, close() {} });
  }, { ...fixture, state: 'sketch', fromDomain: 'layout', ownerName: '版图负责人' });
  assert.deepEqual(await headerActions(), ['close']);
  assert.equal(await L('.cr-rail [data-review]').count(), 0);
  assert.equal(await fork.count(), 0);
  assert(await act('max').isVisible());
  const sandbox = { ...fixture, state: 'sandbox', id: 'S-' + '4'.repeat(32), changes: [],
    baseHash: '', basisSha: base.sha, checks: [{ name: '后仿', status: 'passed', detail: '峰值 0.99 V' }] };
  const openSandbox = (previous, draft = sandbox) => page.evaluate(({ previous, draft }) => {
    window.review = CoreReview.open(document.querySelector('#test'), draft, {
      close() {}, revise() {}, coSync() {}, loadBase: async () => previous,
    });
  }, { previous, draft });
  await openSandbox(base);
  assert.deepEqual(await headerActions(), ['coSync', 'revise', 'close']);
  assert.equal(await fork.count(), 0);
  assert.match(await L('.cr-checkRow').innerText(), /后仿[\s\S]*0\.99 V/);
  const views = L('.cr-sandboxCompare select');
  assert.match(await L('.cr-sandboxCompare .ci-legend').innerText(), /VOUT[\s\S]*基线 V1[\s\S]*沙盒 r3/);
  assert.deepEqual(await L('.ci-stats .ci-delta').allTextContents(), ['Δ +0.09 V', 'Δ +0.19 V']);
  await views.selectOption({ label: '波形叠加 · ISENSE' });
  assert.deepEqual(await L('.ci-stats .ci-delta').allTextContents(), ['Δ -1.95 µA', 'Δ -0.11 µA']);
  await size(320);
  for (const label of ['原理图并排对照', '版图并排对照']) {
    await views.selectOption({ label });
    assert.equal(await L('.ci-pair .dv-canvas').count(), 2);
    await size(320);
  }
  await size(1450);
  await openSandbox(base, { ...sandbox, baseHash: hash });
  assert.match(await L('.cr-sandboxCompare').innerText(), /未找到指纹匹配/);
  assert.equal(await L('.ci-wave, .ci-pair').count(), 0);
  await openSandbox({ ...base, projectId: 'P-other' });
  assert.equal(await L('.ci-wave, .ci-pair').count(), 0);
  await openSandbox(base, { ...sandbox, basisSha: '', comparison: { ...current.comparison, rows: [] } });
  assert.equal(await L('.cr-sandboxCompare .ci-wave').count(), 1);
  await openSandbox(null, { ...sandbox, basisSha: '' });
  assert.equal(await L('.cr-sandboxCompare').count(), 0);
  console.log('PASS peer fork in rail, sandbox check and pinned wave/drawing comparisons without diff rows.');
  await page.evaluate(() => window.review.destroy());
  assert.equal(await L('#test .cr-root').count(), 0);
  const theme = async (name) => {
    await page.evaluate((key) => {
      document.documentElement.dataset.theme = key;
      window.dispatchEvent(new Event('aw-themechange'));
    }, name);
    await wait();
  };
  const inspect = async (record = current, previous = base, focus = { index: 0 }) => {
    await page.evaluate(({ current, base, focus }) => {
      window.notes = [];
      window.inspector = CoreReview.inspect(document.querySelector('#test'), {
        current, base, focus,
        onBack: () => notes.push('back'),
        onClose: () => notes.push('close'),
        onFull: () => notes.push('full'),
      });
    }, { current: record, base: previous, focus });
    await wait();
  };
  const focus = async (target) => {
    await page.evaluate((f) => inspector.focus(f), target);
    await wait();
  };
  const active = L('.ci-row[aria-pressed=true]');
  const panes = L('.ci-pane');
  const ids = () => L('.ci-pane .dv-root').evaluateAll((els) => els.map((el) => el.dataset.selectedId));
  const wave = L('canvas.ci-wave');
  // Alternate the long side. Keep the old 16/17 boundary unitless to catch a .ci-long override.
  const tiers = [
    [10, 'sm', 17], [11, 'md', 15], [16, 'md', 15], [17, 'md', 15], [18, 'md', 15], [19, 'lg', 13.5],
    [32, 'lg', 13.5], [33, 'xl', 12.5], [72, 'xl', 12.5], [73, 'xl', 12.5],
  ];
  const changes = tiers.map(([length], i) => {
    const unit = length === 16 || length === 17 ? '' : 'mV';
    const value = '9'.repeat(length - (unit ? 3 : 0));
    return {
      group: '核验记录', name: '长度 ' + length, before: i % 2 ? '0' : value,
      after: i % 2 ? value : '1', unit, why: longText,
    };
  });
  await size(360);
  await inspect({ ...current, comparison: null, changes });
  for (const [index, [length, tier, fontSize]] of tiers.entries()) {
    await focus({ index });
    const values = L('.ci-values');
    assert.equal(await values.getAttribute('data-val-tier'), tier, 'length ' + length);
    assert.deepEqual(await L('.ci-before, .ci-after').evaluateAll((els) =>
      els.map((el) => parseFloat(getComputedStyle(el).fontSize))), [fontSize, fontSize]);
    if (length === 17 || length >= 32) assert(await values.evaluate((el) => el.classList.contains('ci-long')));
    if (tier === 'lg' || tier === 'xl')
      assert.match(await L('.ci-before').evaluate((el) => getComputedStyle(el).fontFamily), /monospace/);
    if (tier === 'xl') {
      const [left, arrow, right] = await values.evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' '));
      assert(left === right && arrow === '20px');
    }
    if (length <= 72) assert.equal(await values.locator('.cr-expand:visible').count(), 0);
  }
  await checkClamp(page, '.ci-after', changes.at(-1).after + ' mV', 3);
  await checkClamp(page, '.ci-note', longText, 3);
  assert.deepEqual(await notes(), []);
  await size(766);
  assert(await L('.ci-after + .cr-expand').isHidden(), 'wide badge fits without a toggle');
  await size(360);
  assert(await L('.ci-after + .cr-expand').isVisible(), 'toggle returns when text wraps again');
  const multiline = '10  20  30\n'.repeat(8) + '40';
  await inspect({ ...current, comparison: null, changes: [
    { group: '核验记录', name: '样本序列', before: multiline, after: longText },
  ] });
  await checkClamp(page, '.ci-before', multiline, 3);
  await checkClamp(page, '.ci-after', longText, 3);
  console.log('PASS value tiers including units, complete drawer values and independently expandable notes.');
  await size(560);
  await inspect({ ...current, comparison: null, changes: [
    { name: 'R1 说明', before: '短', after: '输入支路的附加描述'.repeat(2) },
  ] });
  const tops = await L('.ci-pair .dv-canvas').evaluateAll((els) => els.map((el) => el.getBoundingClientRect().top));
  assert(tops.length === 2 && tops[0] === tops[1], 'unequal captions must keep both canvases level');
  await size(766);
  await inspect();
  const header = await L('.ci-head').innerText();
  for (const part of [fixture.subject, 'V1 → V2', hash.slice(0, 12), '待审阅', '返回知识'])
    assert(header.includes(part), 'missing inspector header ' + part);
  assert.equal(await L('button.ci-row[data-index]').count(), current.comparison.rows.length);
  assert.equal(await L('.ci-before').innerText(), '1u');
  assert.equal(await L('.ci-after').innerText(), '2u');
  assert.deepEqual(await panes.evaluateAll((els) => els.map((e) => e.dataset.side)), ['base', 'current']);
  assert.deepEqual(await ids(), ['r1', 'r1']);
  assert.deepEqual(await L('.ci-pane [data-dv-parameter=w] b').allTextContents(), ['1u', '2u']);
  const zooms = () => L('.ci-pane .dv-zoom').allTextContents();
  const original = await zooms();
  await L('.ci-pane[data-side=current] [data-dv-action=in]').click();
  await wait();
  const after = await zooms();
  assert(after[0] === after[1] && after[1] !== original[1]);
  await L('.ci-locate').click();
  await wait();
  assert.deepEqual(await zooms(), original);
  await capture('compare');
  await focus({ objectId: 'a' });
  assert.equal(await active.getAttribute('data-index'), '1');
  assert.deepEqual(await ids(), ['a', 'a']);
  assert.equal(await L('.dv-compact[data-mode=layout]').count(), 2);
  for (const width of [360, 390, 500, 559, 560, 750, 1010, 1450]) {
    await size(width);
    const [a, b] = await panes.evaluateAll((els) => els.map((el) => el.getBoundingClientRect().toJSON()));
    if (width < 560) assert(a.bottom <= b.top, 'narrow panes must stack at ' + width);
    else assert(a.right <= b.left && a.top === b.top, 'wide panes must align at ' + width);
  }
  await size(766);
  await theme('light');
  assert(await sampleColor(L('.dv-canvas').first()) > 200);
  await capture('layout-light');
  await theme('dark');
  assert(await sampleColor(L('.dv-canvas').first()) < 90);
  await page.evaluate(() => {
    const proto = CanvasRenderingContext2D.prototype;
    window.traces = new Set();
    window.stroke = proto.stroke;
    proto.stroke = function (...args) {
      if (this.canvas.classList.contains('ci-wave') && this.lineWidth === 2)
        traces.add([this.strokeStyle, this.getLineDash().join(',')].join('/'));
      return stroke.apply(this, args);
    };
  });
  await focus({ signal: 'VOUT' });
  assert.equal(await active.getAttribute('data-index'), '2');
  assert.equal(await panes.count(), 0);
  assert.equal(await wave.count(), 1);
  const traces = await page.evaluate(() => {
    CanvasRenderingContext2D.prototype.stroke = stroke;
    return [...window.traces];
  });
  assert.equal(traces.length, 2);
  assert(traces.some((t) => t.endsWith('/')) && traces.some((t) => !t.endsWith('/')));
  const tracePixels = () => wave.evaluate((el) => {
    const rgb = (name) => {
      const hex = getComputedStyle(el).getPropertyValue(name).trim();
      return hex.slice(1).match(/../g).map((x) => parseInt(x, 16));
    };
    const data = el.getContext('2d').getImageData(0, 0, el.width, el.height).data;
    return ['--cr-blue', '--cr-trace'].map((color) => {
      let count = 0;
      const [r, g, b] = rgb(color);
      for (let i = 0; i < data.length; i += 4)
        if (data[i] === r && data[i + 1] === g && data[i + 2] === b) count++;
      return count;
    });
  });
  assert((await tracePixels()).every((n) => n > 90), 'both traces must contain real pixels');
  assert.deepEqual(await L('.ci-stats .ci-delta').allTextContents(), ['Δ +0.09 V', 'Δ +0.19 V']);
  assert(await L('.ci-stat').evaluateAll((rows) => rows.every((row) =>
    row.firstElementChild.offsetWidth === 56 &&
    [...row.children].slice(1).every((cell) => getComputedStyle(cell).textAlign === 'right'))));
  const cursor = L('.ci-cursor');
  await wave.hover();
  assert.match(await cursor.innerText(), /V1[\s\S]*V2[\s\S]*Δ/);
  await wave.evaluate((c) => {
    const r = c.getBoundingClientRect();
    // Halfway along the plot, between samples on both grids.
    c.dispatchEvent(new PointerEvent('pointerdown', {
      pointerType: 'touch', clientX: r.left + (82 + c.clientWidth - 19) / 2,
    }));
  });
  assert.match(await cursor.innerText(), /2\.5 ns[\s\S]*V1\s+0\.85 V[\s\S]*V2\s+0\.73 V[\s\S]*Δ -0\.12 V[\s\S]*插值/);
  await capture('overlay');
  await wave.press('End');
  assert.match(await cursor.innerText(), /0\.8 V[\s\S]*0\.99 V[\s\S]*Δ \+0\.19 V/);
  await theme('light');
  assert(await sampleColor(wave) > 200);
  assert((await tracePixels()).every((n) => n > 90));
  assert.match(await cursor.innerText(), /Δ \+0\.19 V/);
  for (const width of [1450, 900, 560, 500, 360]) await size(width);
  await capture('overlay-narrow');
  await L('.ci-row[data-index="3"]').click();
  assert.match(await L('.ci-legend').innerText(), /ISENSE/);
  assert.deepEqual(await L('.ci-stats .ci-delta').allTextContents(), ['Δ -1.95 µA', 'Δ -0.11 µA']);
  await focus({ name: '来源 · 说明' });
  assert.equal(await active.getAttribute('data-index'), '4');
  assert.equal(await L('.ci-root img, .ci-root canvas').count(), 0);
  assert.equal(await L('.ci-before').innerText(), '<img src=x>');
  await size(360);
  await L('.ci-next').click();
  assert.deepEqual(await ids(), ['r1', 'r1']);
  await L('.ci-back').click();
  await L('.ci-full').click();
  await L('.ci-close[data-do=closeDrawer]').click();
  assert.deepEqual(await notes(), ['back', 'full', 'close']);
  await inspect({ ...current, comparison: { ...current.comparison, baseSha: hash } }, null);
  assert.equal(await L('.ci-row').count(), fixture.changes.length);
  assert.equal(await active.innerText(), '输入电阻');
  assert.equal(await panes.count(), 1);
  assert.equal(await panes.getAttribute('data-side'), 'current');
  await inspect(current, { ...base, sha: hash }, { signal: 'VOUT' });
  assert.match(await L('.ci-notice').innerText(), /指纹/);
  assert.equal(await L('.ci-legend .ci-base').count(), 0);
  await wave.hover();
  assert.match(await cursor.innerText(), /V2/);
  assert.doesNotMatch(await cursor.innerText(), /V1|Δ/);
  const partial = structuredClone(base);
  partial.geometry.wave.t[0] = 1e-9;
  await inspect(current, partial, { signal: 'VOUT' });
  await wave.press('Home');
  assert.match(await cursor.innerText(), /V1\s+超出时间窗[\s\S]*V2\s+0 V[\s\S]*Δ —/);
  partial.geometry.wave.series[1].unit = 'mV';
  await inspect(current, partial, { signal: 'VOUT' });
  assert.match(await L('.ci-notice').innerText(), /单位不一致/);
  assert.equal(await L('.ci-legend .ci-base,.ci-stats .ci-delta').count(), 0);
  await inspect({ ...current, changes: [
    { name: 'R1 阻值', before: '1.2', after: '1.5', unit: 'kΩ' },
    { name: 'r1/body · 顶点', group: '原理图图形' },
    { name: 'r1/P · 网络', group: '原理图引脚' },
  ], comparison: null });
  assert.deepEqual(await ids(), ['r1', 'r1']);
  await focus({ index: 1 });
  assert.deepEqual(await ids(), ['body', 'body']);
  await focus({ index: 2 });
  assert.deepEqual(await ids(), ['r1', 'r1']);
  await page.evaluate(({ current, base }) => {
    window.inspector = CoreReview.inspect(document.querySelector('#test'), { current, base });
  }, { current, base });
  await L('.ci-full').click();
  await L('.ci-record[open] .cr-root').waitFor();
  assert.equal(await L('.ci-record [data-review=approve], .ci-record [data-review=return]').count(), 0);
  await L('.ci-record [data-review=close]').click();
  assert.equal(await L('.ci-record').count(), 0);
  assert(await L('.ci-full').evaluate((el) => el === document.activeElement));
  await page.evaluate(() => { inspector.destroy(); inspector.destroy(); inspector.focus({ index: 0 }); });
  assert.equal(await L('#test > *').count(), 0);
  console.log('PASS inspect native selection, responsive pair, hash guard, two time grids, dashed overlay, cursor and themes.');

  const lifecycle = await page.evaluate(({ current, base }) => {
    const host = document.querySelector('#test'), proto = HTMLCanvasElement.prototype;
    const Observer = window.ResizeObserver, original = proto.getContext, active = new Set();
    const counts = [];
    let api;
    try {
      window.ResizeObserver = class extends Observer {
        observe(el) { active.add(this); super.observe(el); }
        disconnect() { active.delete(this); super.disconnect(); }
      };
      api = CoreReview.inspect(host, { current, base });
      counts.push(active.size);
      api.focus({ index: 4 }); // The long value's resize observer must retire with this selection.
      api.focus({ signal: 'VOUT' });
      counts.push(active.size);
      api.focus({ objectId: 'a' });
      counts.push(active.size);
      proto.getContext = () => null;
      for (const index of [0, 2]) {
        api.focus({ index });
        counts.push([active.size, !!host.querySelector('.ci-fallback'), host.querySelectorAll('canvas').length]);
      }
      // A failure after a successful first pane must detach that pane too.
      let n = 0;
      proto.getContext = function (...args) {
        if (++n === 2) throw Error('second pane unavailable');
        return original.apply(this, args);
      };
      api.focus({ index: 1 });
      counts.push([active.size, !!host.querySelector('.ci-fallback'), host.querySelectorAll('canvas').length]);
      proto.getContext = original;
      api.focus({ index: 0 });
      api = CoreReview.inspect(host, { current, focus: { signal: 'VOUT' } });
      counts.push(active.size);
    } finally {
      api?.destroy();
      window.ResizeObserver = Observer;
      proto.getContext = original;
    }
    counts.push(active.size);
    return counts;
  }, { current, base });
  assert.deepEqual(lifecycle, [2, 1, 2, [0, true, 0], [0, true, 0], [0, true, 0], 1, 0]);
  await size(1450);
  await page.evaluate(({ current, base }) => {
    window.requests = 0;
    window.review = CoreReview.open(document.querySelector('#test'), current, {
      decide() {},
      loadBase() {
        requests++;
        if (requests === 2) return Promise.reject(Error('基线暂不可用'));
        if (requests >= 4) return new Promise((resolve) => { window.finishLoad = () => resolve(base); });
        return Promise.resolve(base);
      },
    });
  }, { current, base });
  await wait();
  const open = L('.cr-diff .ci-open'), drawer = L('.ci-drawer');
  assert.equal(await open.count(), current.comparison.rows.length);
  assert.equal(await page.evaluate(() => requests), 0, 'load lazily');
  await L('.cr-note').fill('保留审阅草稿');
  await open.nth(1).click();
  await drawer.locator('.ci-pane[data-side=base]').waitFor();
  assert.equal(await drawer.locator('.ci-back').count(), 0);
  assert.deepEqual(await ids(), ['a', 'a']);
  await size(1450);
  await capture('drawer');
  await drawer.locator('.dv-canvas').first().press('Escape');
  await drawer.waitFor({ state: 'detached' });
  assert(await open.nth(1).evaluate((el) => el === document.activeElement));
  assert.equal(await L('.cr-note').inputValue(), '保留审阅草稿');
  await open.first().click();
  await drawer.locator('.ci-pane[data-side=current]').waitFor();
  assert.equal(await panes.count(), 1);
  await drawer.locator('.ci-close').click();
  assert(await open.first().evaluate((el) => el === document.activeElement));
  await open.nth(2).click();
  await wave.waitFor();
  assert.equal(await drawer.locator('.ci-legend .ci-base').count(), 1);
  for (const [name, light] of [['dark', false], ['light', true]]) {
    await theme(name);
    for (const selector of ['.cr-trace', '.ci-wave', '.cr-drawing .dv-canvas'])
      assert.equal(await sampleColor(L(selector)) > 200, light, selector + ' ' + name);
  }
  await page.mouse.click(12, 80);
  await drawer.waitFor({ state: 'detached' });
  assert(await open.nth(2).evaluate((el) => el === document.activeElement));
  await open.nth(1).click();
  await page.keyboard.press('Escape');
  await drawer.waitFor({ state: 'detached' });
  await page.evaluate(() => finishLoad());
  await wait();
  assert.equal(await L('.ci-root').count(), 0, 'late response resurrected drawer');
  await open.nth(3).click();
  await page.evaluate(() => { review.destroy(); finishLoad(); });
  await wait();
  assert.equal(await L('#test > *, .ci-drawer').count(), 0);
  console.log('PASS observer teardown, null canvas, throwing viewer, lazy base, modal, focus return and late responses.');

  const standalone = await ctx.newPage();
  standalone.setDefaultTimeout(3400);
  await standalone.emulateMedia({ colorScheme: 'dark' });
  const data = {
    ...current, title: '</script><img src=x onerror=window.changed=true>' + longText, state: 'approved',
    summary: longText, checks: [{ ...fixture.checks[0], detail: longText }], feedback,
    changes: [{ ...fixture.changes[0], why: longText }],
    sysReadAudit: [{ job: 'W-003', op: 'read', path: 'fixture.txt', bytes: 1234, status: 'ok' }],
  };
  const encoded = JSON.stringify(data)
    .replaceAll('<', '\\u003c')
    .replaceAll('>', '\\u003e')
    .replaceAll('&', '\\u0026');
  const html =
    "<!doctype html><html lang=\"zh-CN\"><meta charset=\"UTF-8\"><meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-offline1234'; connect-src 'none'; form-action 'none'; base-uri 'none'\">" +
    '<style>' +
    css +
    '</style><body class="cr-offline"><main id="aw-review"></main>' +
    '<script nonce="offline1234" type="application/json" id="aw-material">' +
    encoded +
    '</script>' +
    '<script nonce="offline1234">' +
    script +
    '\n;CoreReview.renderRecord(document.getElementById("aw-review"),JSON.parse(document.getElementById("aw-material").textContent),{offline:true});</script></body></html>';
  await standalone.setContent(html);
  assert.equal(await standalone.locator('.cr-title').innerText(), data.title);
  assert.equal(await standalone.locator('img,textarea').count(), 0);
  assert.equal(
    await standalone.locator('[data-review=approve],[data-review=return],[data-review=download]').count(),
    0,
  );
  assert.equal(await standalone.locator('.dv-root').count(), 1);
  assert.equal(await standalone.locator('.cr-trace').count(), 1);
  assert.match(await standalone.locator('.cr-boundary').innerText(), /离线/);
  const visibleNotes = standalone.locator('.cr-feedback:visible .cr-prose');
  const history = standalone.locator('.cr-history button.cr-expand').filter({ hasText: '展开其余 7 条历史反馈' });
  assert.deepEqual(await visibleNotes.allTextContents(), feedback.slice(-3).map((item) => item.note));
  assert.equal(await history.getAttribute('aria-expanded'), 'false');
  await history.click();
  assert.deepEqual(await visibleNotes.allTextContents(), feedback.map((item) => item.note));
  await checkClamp(standalone, '.cr-feedback:first-of-type .cr-prose', feedback[0].note, 3);
  await standalone.locator('.cr-history button.cr-expand[aria-expanded=true]').click();
  assert.equal(await visibleNotes.count(), 3);
  await checkClamp(standalone, '.cr-title', data.title, 2);
  await checkClamp(standalone, '.cr-summary .cr-prose', longText, 4);
  await checkClamp(standalone, '.cr-checkRow .cr-prose', longText, 3);
  assert.equal(await standalone.locator('.cr-expand[data-review]').count(), 0);
  for (const [table, expected] of [
    ['diff', { 3: 'right', 4: 'right', 6: 'center' }],
    ['changes', { 2: 'right', 3: 'right', 4: 'center' }],
    ['audit', { 4: 'right' }],
  ]) {
    const align = await standalone.locator('.cr-' + table + ' tbody tr:first-child > *')
      .evaluateAll((cells) => cells.map((cell) => getComputedStyle(cell).textAlign));
    for (const [column, side] of Object.entries(expected)) assert.equal(align[column - 1], side, table + column);
  }
  await standalone.emulateMedia({ media: 'print' });
  assert.equal(await visibleNotes.count(), 10);
  assert.equal(await standalone.locator('.cr-expand:visible').count(), 0);
  assert(await standalone.locator('.cr-title, .cr-prose, .cr-changes .cr-clamp').evaluateAll((nodes) =>
    nodes.every((el) => el.clientHeight > 0 && el.scrollHeight <= el.clientHeight + 1)));
  await standalone.emulateMedia({ media: 'screen' });
  assert.equal(await visibleNotes.count(), 3);
  console.log('PASS 10 × 2500-character feedback, offline text toggles, table alignment and full print output.');
  await standalone.locator('.ci-open').nth(2).click();
  await standalone.locator('.ci-drawer .ci-wave').waitFor();
  assert.equal(await standalone.locator('.ci-legend .ci-base').count(), 0);
  assert.equal(await standalone.locator('.ci-legend .ci-current').count(), 1);
  for (const scheme of ['light', 'dark', 'light']) {
    await standalone.emulateMedia({ colorScheme: scheme });
    await standalone.waitForFunction((light) =>
      [...document.querySelectorAll('canvas')].every((c) => (c.getContext('2d').getImageData(0, 0, 1, 1).data[0] > 200) === light),
    scheme === 'light');
    assert.equal(await standalone.evaluate(() => getComputedStyle(document.body).colorScheme), scheme);
  }
  await standalone.locator('.ci-full').click();
  assert.equal(await standalone.locator('.ci-drawer').count(), 0);
  assert(await standalone.locator('.ci-open').nth(2).evaluate((el) => el === document.activeElement));
  for (const width of [1450, 900, 750, 390, 360]) {
    await standalone.setViewportSize({ width, height: 810 });
    await standalone.locator('.ci-open').first().click();
    await standalone.locator('.ci-pane[data-side=current] .dv-canvas').waitFor();
    assert.equal(await standalone.locator('.ci-pane').count(), 1);
    assert(await standalone.evaluate(() => {
      const drawer = document.querySelector('.ci-drawer'), root = document.querySelector('.ci-root');
      return drawer.getBoundingClientRect().right <= innerWidth && root.scrollWidth <= root.clientWidth + 1 &&
        document.documentElement.scrollWidth <= innerWidth;
    }), 'offline drawer overflow at ' + width);
    await standalone.locator('.ci-close').click();
  }
  await standalone.locator('[data-dv-action=layout]').click();
  const canvas = standalone.locator('.dv-canvas');
  await canvas.press('m');
  await canvas.click({ position: { x: 70, y: 110 } });
  await canvas.click({ position: { x: 295, y: 98 } });
  await standalone.locator('.dv-measure').filter({ hasText: '曼哈顿' }).waitFor();
  assert.match(await standalone.locator('.dv-measure').innerText(), /ΔX.*µm/);
  await standalone.keyboard.press('Escape');
  assert(await standalone.locator('.dv-measure').isHidden());
  await standalone.setViewportSize({ width: 320, height: 720 });
  assert(await standalone.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
    getComputedStyle(document.querySelector('#aw-review')).paddingLeft === '8px'));
  assert.deepEqual(errors, []);
  console.log(
    'PASS Chrome ' +
      browser.version() +
      ' · isolated review, evidence, decisions, geometry annotation, raw extrema, offline CSP, widths 320–1450.',
  );
  await ctx.close();
}
(async () => {
  const b = await pw.chromium.launch({ headless: true, channel: process.env.AW_CHANNEL || 'chrome' });
  try {
    await run(b);
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
