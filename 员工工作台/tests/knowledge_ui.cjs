'use strict';
// Offline regression test. No workbench server, engineer profile, or generated HTML fixture.
const assert = require('node:assert/strict');
const path = require('node:path');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}

function fixture() {
  const ref = (id, rev = 1) => ({ id, rev });
  const card = (id, kind, title, extra = {}) => ({
    id, code: 'K' + id.slice(1).padStart(3, '0'), kind, title, rev: 1, refs: [], state: 'active', ...extra,
  });
  const cards = [
    card('k1', 'lesson', '补偿零点与环路带宽', { tags: ['稳定性'], excerpt: '轻载相位裕量的变化' }),
    card('k2', 'rule', '负载阶跃过冲上限', { refs: [ref('k12')] }),
    card('k3', 'target', '过冲不超过 60 mV', { refs: [ref('k1'), ref('k2')] }),
    card('k4', 'evidence', '前仿阶跃响应记录'),
    card('k5', 'decision', '轻载复核采用独立工况'),
    card('k6', 'counterexample', '启动过冲的反例'),
    card('k7', 'lesson', '补偿电容与建立时间', { reviewId: 'M3', state: 'draft' }),
    card('k8', 'rule', '匹配间距约束', { reviewId: 'M3', refs: [ref('k9')], stale: true, staleReasons: ['间距基准已换版'] }),
    card('k9', 'rule', '有源区间距基准', { rev: 2 }),
    card('k10', 'question', '重载裕量是否充足', { sourceKey: 'review|M3|pin', state: 'draft' }),
    card('k11', 'note', '会议随手记', { state: 'draft' }),
    card('k12', 'rule', '撤回的旧规范', { state: 'retired', stale: true }),
    card('k13', 'decision', '匹配版图决策', { sourceKey: 'job|W11|1|hash|p' }),
    card('k14', 'evidence', '输入图纸来源', { sourceJob: 'W20' }),
    card('k15', 'target', '失效规范影响的指标', { refs: [ref('k8')] }),
    card('k16', 'lesson', '共享的依据', { refs: [ref('k1'), ref('k4')] }),
    card('k17', 'note', '<img src=x onerror="window.injected=true"> & "仅作文字"'),
    card('k18', 'target', '循环引用 A', { refs: [ref('k19')] }),
    card('k19', 'decision', '循环引用 B', { refs: [ref('k18')] }),
  ];
  const kinds = ['lesson', 'counterexample', 'rule', 'evidence', 'target', 'decision', 'note', 'question'];
  for (let i = 20; i <= 48; i++) {
    cards.push(card('k' + i, kinds[i % kinds.length], '未使用的项目知识 ' + i));
  }
  const runs = [
    { id: 'R6', task: '温漂结果复核', created: '2026-12-07', state: 'done', steps: [{ id: 'W61', state: 'done' }] },
    { id: 'R4', task: '重载回验', state: 'running', created: '2026-12-06',
      steps: [{ id: 'W41', state: 'running', coreRefs: [ref('k4')], live: '回验负载点' }] },
    { id: 'R3', task: 'LDO 环路补偿', created: '2026-12-05', goalRev: 3, state: 'asking',
      steps: [
        { id: 'W31', state: 'asking', coreRefs: [ref('k3')], coreDynamicRefs: [ref('k4')], coreBasis: 'M0|1|base|approved', live: '等待选择补偿电容' },
        { id: 'W32', state: 'waiting', coreRefs: [ref('k5')] },
      ] },
    { id: 'R2', task: '带隙启动', created: '2026-12-04', state: 'approved',
      steps: [{ id: 'W20', coreRefs: [ref('k6')] }, { id: 'W21', coreRefs: [ref('k9', 2)] }] },
    { id: 'R1', task: '匹配版图', created: '2026-12-03', state: 'done', steps: [{ id: 'W11', coreRefs: [ref('k8')] }] },
    { id: 'R5', task: '停止的工作', state: 'stopped', steps: [{ id: 'W51' }] },
    { id: 'R7', task: '未完成工作', state: 'failed', steps: [{ id: 'W71' }] },
    { id: 'R8', task: '依据失效', state: 'done', stale: true, steps: [{ id: 'W81' }] },
  ];
  const materials = [
    { id: 'M0', major: 1, subject: '补偿网络', sourceJob: 'W20', state: 'approved', isCurrent: true,
      parameters: [{ label: 'Vth', value: 0.77, unit: 'V' }] },
    { id: 'M3', major: 2, subject: '补偿网络', state: 'proposed', sourceJob: 'W31', baseHash: 'base',
      parameters: { Cc: 3.3, 偏移: 0 },
      changes: [{ name: 'Cc', before: 1.8, after: 3.3, unit: 'pF', why: '改善相位裕量' }],
      comparison: { baseId: 'M0', baseSha: 'base', rows: [
        { group: '申报参数', name: 'Cc', before: '2', after: '3.3', unit: 'pF' },
        { group: '原理图', name: 'MMN1 W', before: '4', after: '6', unit: 'µm' },
      ] } },
    { id: 'M4', major: 3, subject: '重载工况', state: 'proposed', sourceJob: 'W41',
      changes: [{ name: 'Cc', before: 3.3, after: 7, unit: 'pF' }] },
    { id: 'M1', major: 1, subject: '历史参考', state: 'approved', isCurrent: false, sourceJob: 'W31',
      parameters: { '已淘汰参数': 23 } },
  ];
  const demands = [{ id: 'DMD1', code: 'DMD-01', title: '回验补偿电容', state: 'delivered',
    targetMaterial: { id: 'M3', major: 2 }, resolvedMaterial: { id: 'M4', major: 3 } }];
  return { cards, runs, materials, demands, project: { id: 'P0', name: 'LDO 电源管理平台', rev: 3, goal: '输出 1.2 V' } };
}

async function loadPage(browser, width, errors) {
  const page = await browser.newPage({ viewport: { width, height: width === 360 ? 844 : 960 }, locale: 'zh-CN' });
  page.setDefaultTimeout(5000);
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (m) => { if (['warning', 'error'].includes(m.type())) errors.push(m.text()); });
  await page.route('**/*', (route) => {
    errors.push('Unexpected request ' + route.request().url());
    return route.abort();
  });
  await page.setContent('<!doctype html><html lang="zh-CN" data-theme="dark"><body style="margin:0">' +
    '<main id="host" style="height:100dvh"></main></body></html>');
  await page.addStyleTag({ path: path.join(__dirname, '..', 'core_knowledge.css') });
  const keys = await page.evaluate(() => Object.keys(window));
  await page.addScriptTag({ path: path.join(__dirname, '..', 'core_knowledge.js') });
  assert.deepEqual(await page.evaluate((before) => Object.keys(window).filter((k) => !before.includes(k)), keys), ['CoreKnowledge']);
  await page.evaluate((snapshot) => {
    const events = new Set(), observers = new Set();
    const proto = EventTarget.prototype, add = proto.addEventListener, remove = proto.removeEventListener;
    proto.addEventListener = function (type, fn, options) {
      if ((this === window && ['aw-themechange', 'blur', 'resize', 'click', 'keydown'].includes(type)) ||
          this === document || (this instanceof Element && this.matches('.ck-root, .ck-root *, .ck-graph, .ck-tabs'))) {
        events.add({ target: this, type, fn });
      }
      return add.call(this, type, fn, options);
    };
    proto.removeEventListener = function (type, fn, options) {
      for (const e of events) if (e.target === this && e.type === type && e.fn === fn) events.delete(e);
      return remove.call(this, type, fn, options);
    };
    const NativeObserver = window.ResizeObserver;
    window.ResizeObserver = class extends NativeObserver {
      observe(...args) { observers.add(this); return super.observe(...args); }
      disconnect() { observers.delete(this); super.disconnect(); }
    };
    const calls = [];
    const callbacks = Object.fromEntries(['onCard', 'onRun', 'onVerify', 'onInspect', 'onClose']
      .map((name) => [name, (...args) => calls.push([name, ...args])]));
    const api = window.CoreKnowledge.open(document.querySelector('#host'), { ...snapshot, ...callbacks });
    window.test = { api, snapshot, callbacks, calls, resources: () => ({
      events: [...events].map((e) => e.type), observers: observers.size,
    }) };
  }, fixture());
  return page;
}

async function checkBounds(page) {
  const overflow = await page.evaluate(() => {
    const selectors = '.ck-root,.ck-toolbar,.ck-lenses,.ck-lenses button,.ck-context,.ck-history,.ck-body,.ck-layer,.ck-items,.ck-detail,' +
      '.ck-item,.ck-entry,.ck-library,.ck-evolution,.ck-map,.ck-inspector,.ck-meta,.ck-rel-links';
    return [...document.querySelectorAll(selectors), document.documentElement]
      .filter((e) => e.scrollWidth > e.clientWidth)
      .map((e) => [e.className, e.clientWidth, e.scrollWidth]);
  });
  assert.deepEqual(overflow, [], 'no horizontal overflow');
}

async function layersTest(page) {
  const L = (selector) => page.locator(selector);
  const ids = () => L('.ck-layer .ck-item.ck-on:not([data-material])').evaluateAll((els) => els.map((e) => e.dataset.id).sort());
  const call = () => page.evaluate(() => window.test.calls.at(-1));
  const select = (key) => L('[data-ck-lens=' + key + ']').click();
  assert.deepEqual(await page.evaluate(() => Object.keys(window.test.api).sort()), ['destroy', 'focus', 'setLens', 'setView', 'update']);
  assert.equal(await L('[data-ck-view=layers]').getAttribute('aria-selected'), 'true');
  assert.equal(await L('.ck-root').getAttribute('data-run'), 'R3', 'asking beats running and more recent deliveries');
  assert.deepEqual(await L('.ck-layer').evaluateAll((els) => els.map((e) => e.dataset.layer)),
    ['experience', 'standard', 'target', 'parameter']);
  assert.deepEqual(await ids(), ['k1', 'k2', 'k3', 'k4', 'k5', 'k6']);
  const p = '.ck-item[data-material="M3"][data-name="Cc"]';
  assert.equal(await L('.ck-layer[data-layer=parameter] .ck-item').count(), 4);
  assert.match(await L(p).innerText(), /2 → 3.3 pF/);
  assert.match(await L('.ck-item[data-name="偏移"]').innerText(), / = 0/);
  assert.equal(await L('.ck-layer [data-id=k12],.ck-item[data-id=k9],.ck-item[data-material=M4]').count(), 0);
  const sample = fixture();
  const totals = [
    ['experience', ['lesson', 'counterexample']], ['standard', ['rule', 'evidence']], ['target', ['target', 'decision']],
  ];
  for (const [layer, kinds] of totals) {
    const active = sample.cards.filter((c) => c.state !== 'retired' && kinds.includes(c.kind)).length;
    assert.equal(await L('.ck-layer[data-layer=' + layer + '] .ck-more').innerText(), '+' + (active - 2) + ' 条未用');
  }
  assert.equal(await L('.ck-layer[data-layer=parameter] .ck-more').innerText(), '+1 条未用');
  await checkBounds(page);
  await L(p).click();
  assert.deepEqual(await ids(), ['k1', 'k2', 'k3', 'k4'], 'only the producing step, with both frozen and dynamic refs');
  assert.equal(await L('.ck-layer[data-layer=parameter] .ck-item').count(), 1, 'siblings are not ancestors');
  assert.equal(await L('.ck-detail [data-ck=verify]').count(), 0);
  await L('.ck-detail [data-ck=inspect]').click();
  assert.deepEqual(await call(), ['onInspect', 'M3', { name: 'Cc' }]);
  const selection = await L('.ck-root').getAttribute('data-focus');
  assert.equal(selection, await L(p).getAttribute('data-id'));
  await page.evaluate(() => window.test.api.update({ materials: window.test.snapshot.materials }));
  assert.equal(await L('.ck-root').getAttribute('data-focus'), selection);
  await L('.ck-detail [data-ck=run]').click();
  assert.deepEqual(await call(), ['onRun', 'R3']);
  await L('.ck-item[data-id=k1]').click();
  assert.deepEqual(await ids(), ['k1', 'k16', 'k3'], 'downstream, without other inputs of a dependent');
  assert.equal(await L('.ck-item[data-material=M3]').count(), 3);
  assert.equal(await L('.ck-item[data-material=M4]').count(), 0);
  await L('.ck-detail [data-ck=card]').click();
  assert.deepEqual(await call(), ['onCard', 'k1']);
  await select('current');
  await L('.ck-item[data-name=Vth]').click();
  assert.deepEqual(await ids(), ['k6'], 'a coreBasis pin uses its original producer');
  await select('draft');
  assert.equal(await L('[data-ck-lens=draft]').getAttribute('aria-pressed'), 'true');
  assert.deepEqual(await ids(), ['k7']);
  await L('.ck-item[data-id=k7]').click();
  await L('.ck-detail [data-ck=verify]').click();
  assert.deepEqual(await call(), ['onVerify', 'k7']);
  await select('stale');
  assert.deepEqual(await ids(), ['k8']);
  await L('.ck-item[data-id=k8]').click();
  assert.deepEqual(await ids(), ['k15', 'k8', 'k9']);
  assert.equal(await L('.ck-detail [data-ck=verify]').count(), 0);
  await select('current');
  assert.equal(await L('.ck-library .ck-group').count(), 4);
  assert.equal(await L('.ck-library .ck-entry').count(), 47);
  assert.equal(await L('.ck-group[data-layer=pending] [data-id=k11]').count(), 1);
  assert.equal(await L('.ck-root img').count(), 0);
  assert.match(await L('.ck-library [data-id=k17]').innerText(), /<img src=x/);
  const search = L('.ck-library input[type=search]'), filter = L('.ck-library select');
  for (const query of ['K001', '补偿零点', '轻载相位', '稳定性']) {
    await search.fill(query);
    assert.equal(await L('.ck-library .ck-entry').count(), 1);
    assert.equal(await L('.ck-library .ck-entry').getAttribute('data-id'), 'k1');
  }
  await L('.ck-library .ck-entry').click();
  assert.deepEqual(await call(), ['onCard', 'k1']);
  await filter.selectOption('stale');
  assert.equal(await L('.ck-library .ck-entry').count(), 0);
  await search.clear();
  assert.equal(await L('.ck-library .ck-entry').getAttribute('data-id'), 'k8');
  for (const [key, size] of [['draft', 3], ['active', 43], ['retired', 1], ['all', 47]]) {
    await filter.selectOption(key);
    assert.equal(await L('.ck-library .ck-entry').count(), size);
  }
  await page.evaluate(() => window.test.api.focus('k18'));
  assert.deepEqual(await ids(), ['k18', 'k19'], 'cyclic refs terminate');
  await page.evaluate(() => window.test.api.setLens('current'));
  await checkBounds(page);
}

async function checkLayout(page) {
  // Check actual SVG geometry after transitions, including the category labels.
  await page.waitForFunction(() => !document.querySelector('.ck-graph[aria-busy=true]'));
  const problems = await page.evaluate(() => {
    const chart = document.querySelector('.ck-graph').getBoundingClientRect();
    const entries = [...document.querySelectorAll('.ck-node,.ck-branch')].map((node) => ({
      id: node.dataset.id || node.dataset.branch, side: node.dataset.side, rect: node.getBoundingClientRect(),
    }));
    const cx = chart.left + chart.width / 2, cy = chart.top + chart.height / 2;
    const invalid = [];
    for (const [i, { id, rect: a, side }] of entries.entries()) {
      if (a.width < 1 || a.height < 1 || a.x < chart.x - 1 || a.y < chart.y - 1 ||
        a.right > chart.right + 1 || a.bottom > chart.bottom + 1) invalid.push('bounds ' + id);
      if ((side === 'left' && a.right > cx) || (side === 'right' && a.left < cx) ||
          (side === 'center' && (Math.abs(a.left + a.width / 2 - cx) > 1 || Math.abs(a.top + a.height / 2 - cy) > 1))) {
        invalid.push('placement ' + id);
      }
      for (const other of entries.slice(i + 1)) {
        const b = other.rect;
        if (Math.min(a.right, b.right) - Math.max(a.x, b.x) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.y, b.y) > 1) {
          invalid.push('overlap ' + id + '/' + other.id);
        }
      }
    }
    for (const edge of document.querySelectorAll('.ck-edge')) {
      if (!edge.getAttribute('d') || /NaN|undefined|Infinity/.test(edge.getAttribute('d'))) invalid.push('path');
    }
    return invalid;
  });
  assert.deepEqual(problems, []);
}

async function libraryTest(page) {
  const L = (selector) => page.locator(selector);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.evaluate(() => {
    const { api, snapshot } = window.test;
    api.update({ cards: snapshot.cards.map((c) => {
      if (c.id === 'k2') return { ...c, code: 'M001' };
      if (c.id === 'k4') return { ...c, library: 'personal' };
      if (c.id === 'k3') return { ...c, library: 'project' };
      return c;
    }) });
  });
  const search = L('.ck-library input');
  await search.fill('本人知识');
  assert.deepEqual(await L('.ck-entry .ck-code').allTextContents(), ['M001', 'K004']);
  await search.fill('M001');
  assert.equal(await L('.ck-entry .ck-library-badge').innerText(), '本人');
  await search.fill('K001');
  assert.equal(await L('.ck-entry .ck-library-badge').innerText(), '项目');
  await search.fill('');
  const colors = new Set();
  for (const theme of ['dark', 'light']) {
    await page.evaluate((theme) => {
      document.documentElement.dataset.theme = theme;
      window.dispatchEvent(new Event('aw-themechange'));
    }, theme);
    for (const width of [320, 390, 406, 684, 1110, 1440, 1920]) {
      await page.setViewportSize({ width, height: 800 });
      await page.evaluate(() => {
        window.test.api.setView('layers');
        window.test.api.setLens('current');
      });
      assert.equal(await L('.ck-item[data-material] .ck-library-badge').count(), 0);
      for (const [id, library, label] of [['k1', 'project', '项目'], ['k2', 'personal', '本人']]) {
        const mark = L('.ck-item[data-id=' + id + '] .ck-library-badge[data-library=' + library + ']');
        assert.equal(await mark.innerText(), label);
        colors.add(await mark.evaluate((el) => getComputedStyle(el).color));
        await page.evaluate((id) => window.test.api.focus(id), id);
        assert.equal(await L('.ck-detail .ck-library-badge').innerText(), label);
        await checkBounds(page);
        await page.evaluate(() => window.test.api.setLens('current'));
      }
      await page.evaluate(() => window.test.api.focus('k3'));
      assert.match(await L('.ck-detail .ck-info').innerText(), /项目 K001 R1、本人 M001 R1/);
      await page.evaluate(() => {
        window.test.api.setView('evolution');
        window.test.api.focus('k3');
      });
      assert.equal(await L('.ck-inspector .ck-meta .ck-library-badge').innerText(), '项目');
      assert.equal(await L('.ck-rel-links [data-id=k2] .ck-library-badge').innerText(), '本人');
      assert.equal(await L('.ck-node:not([data-type=card]) .ck-library-badge').count(), 0);
      const codes = await L('.ck-node[data-type=card] > text:first-of-type').allTextContents();
      assert.ok(codes.every((code) => /^[KM]\d{3}$/.test(code)), 'no clipped card codes at ' + width + 'px');
      for (const [id, code, label] of [['k1', 'K001', '项目'], ['k2', 'M001', '本人']]) {
        const node = L('.ck-node[data-id=' + id + ']');
        assert.equal(await node.locator('text').first().textContent(), code);
        assert.equal(await node.locator('.ck-library-badge').textContent(), label);
        assert.ok((await node.getAttribute('aria-label')).includes(label + '知识'));
      }
      await checkBounds(page);
      await checkLayout(page);
      await page.evaluate(() => window.test.api.focus('k2'));
      assert.equal(await L('.ck-inspector .ck-meta .ck-library-badge').innerText(), '本人');
      await checkBounds(page);
    }
  }
  assert.equal(colors.size, 4, 'distinct library colors in both themes');
}

async function longContentTest(page) {
  const code = 'W'.repeat(40), title = '宽'.repeat(120);
  const excerpt = '摘要关键词' + '参数约束'.repeat(60);
  const body = '正文关键词' + '逐项核查负载阶跃条件。'.repeat(130) + '<img src=x onerror="window.injected=true">';
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.evaluate(({ code, title, excerpt, body }) => {
    const source = { id: 'source', kind: 'rule', code, title, excerpt, body, reviewId: 'drawing',
      stale: true, staleReasons: ['原始依据已经换版。'.repeat(100)] };
    const children = Array.from({ length: 13 }, (_, i) => ({
      id: 'child' + i, kind: 'target', code, title, refs: ['source'], state: 'draft',
    }));
    window.test.api.update({
      project: { id: 'wide', name: title }, cards: [source, ...children], demands: [],
      runs: [{ id: 'run', code, task: title, state: 'running', steps: [{ id: 's', coreRefs: ['source'] }] }],
      materials: [{ id: 'drawing', subject: title, state: 'proposed' }],
    });
  }, { code, title, excerpt, body });

  for (const width of [320, 360, 545, 546, 752, 753, 920, 921, 1080, 1120, 1180, 1244, 1440, 1920]) {
    await page.setViewportSize({ width, height: 800 });
    await page.evaluate(() => window.test.api.setView('layers'));
    await checkBounds(page);
    const offsets = await page.locator('.ck-layer + .ck-layer').evaluateAll((layers) => layers.map((layer) => {
      const arrow = getComputedStyle(layer, '::before');
      const shift = new DOMMatrixReadOnly(arrow.transform).m41;
      return parseFloat(arrow.left) + parseFloat(arrow.width) / 2 + shift - layer.clientWidth / 2;
    }));
    assert.ok(offsets.length === 3 && offsets.every((dx) => Math.abs(dx) < 0.5), 'arrow centers at ' + width + 'px: ' + offsets);
    await page.evaluate(() => window.test.api.setView('evolution'));
    await checkBounds(page);
    await checkLayout(page);
    const map = await page.locator('.ck-map').boundingBox();
    const inspector = await page.locator('.ck-inspector').boundingBox();
    if (width >= 921) {
      assert.ok(map.width >= 680);
      assert.ok(Math.abs(inspector.width - Math.min(width * 0.382, width - 680, 440)) < 1);
    } else assert.equal(inspector.width, width <= 752 ? map.width : 208);
    assert.match(await page.locator('.ck-node[data-id=run] text').first().textContent(), /^W+…$/);
    const violations = await page.locator('.ck-node').evaluateAll((nodes) => nodes.flatMap((node) => {
      const card = node.querySelector('.ck-node-card').getBoundingClientRect();
      const labels = [...node.querySelectorAll('text')].map((t) => t.getBoundingClientRect());
      const aim = node.querySelector('g[data-ck=focus]')?.getBoundingClientRect();
      const outside = labels.some((r) => !r.width || r.left < card.left || r.right > card.right ||
        r.top < card.top || r.bottom > card.bottom);
      const intersects = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
      const overlap = labels.some((r, i) => (aim && intersects(r, aim)) || labels.slice(i + 1).some((s) => intersects(r, s)));
      return outside || overlap ? [node.dataset.id] : [];
    }));
    assert.deepEqual(violations, [], 'SVG text inside cards and clear of badges at ' + width + 'px');
  }

  await page.setViewportSize({ width: 1180, height: 800 });
  const L = (selector) => page.locator(selector);
  async function clamped(selector, lines) {
    const result = await L(selector).evaluate((e) => {
      const style = getComputedStyle(e);
      return [Number(style.webkitLineClamp), e.scrollHeight > e.clientHeight, style.overflowY === 'auto'];
    });
    assert.deepEqual(result, [lines, true, false], selector);
  }
  async function expand(control, label) {
    assert.equal(await control.getAttribute('type'), 'button');
    assert.equal(await control.getAttribute('aria-expanded'), 'false');
    assert.equal(await control.innerText(), label);
    await control.click();
    assert.equal(await control.getAttribute('aria-expanded'), 'true');
    assert.equal(await control.innerText(), '收起');
  }
  await page.evaluate(() => window.test.api.setView('layers'));
  for (const term of ['摘要关键词', '正文关键词']) {
    await L('.ck-library input').fill(term);
    assert.equal(await L('.ck-entry').getAttribute('data-id'), 'source');
  }
  await L('.ck-item[data-id=source]').click();
  const derivation = L('.ck-detail .ck-info .ck-expand');
  await clamped('.ck-info strong', 2);
  await clamped('.ck-info span', 3);
  await expand(derivation, '展开推导');
  assert.equal(await L('.ck-info > :is(strong, span)').evaluateAll((els) => els.every((e) => e.scrollHeight <= e.clientHeight)), true);
  await derivation.click();
  await clamped('.ck-info span', 3);
  for (const key of ['card', 'inspect', 'trace']) assert.ok(await L('.ck-detail > .ck-actions [data-ck=' + key + ']').isVisible());
  await L('.ck-detail [data-ck=trace]').click();

  const summary = '.ck-inspector p:not(.ck-warning)';
  const sections = [['.ck-inspector h3', 2, '展开标题'], [summary, 5, '展开全文'], ['.ck-warning', 3, '展开失效原因']];
  for (const [selector, lines, label] of sections) {
    await clamped(selector, lines);
    await expand(L(selector + ' + .ck-expand'), label);
    assert.ok(await L(selector).evaluate((e) => e.scrollHeight <= e.clientHeight));
  }
  assert.equal(await L(summary).textContent(), body);
  assert.equal(await L('.ck-root img').count(), 0);
  assert.equal(await L('.ck-rel-links [data-id=child0]').getAttribute('title'), code + ' · ' + title);
  const inspector = L('.ck-inspector');
  // A short final page must preserve even the old bottom scroll position.
  const top = await inspector.evaluate((e) => {
    e.scrollTop = e.scrollHeight;
    const before = e.scrollTop;
    e.querySelector('[data-ck=relation-page]:last-child').click();
    return before;
  });
  assert.ok(top > 0);
  assert.equal(await inspector.evaluate((e) => e.scrollTop), top);
  assert.ok(await L('.ck-rel-links [data-id=child12]').isVisible());
  assert.equal(await L('.ck-inspector .ck-expand[aria-expanded=true]').count(), 3);
  assert.equal(await L(summary).textContent(), body);
  for (const [selector, lines] of sections) {
    await L(selector + ' + .ck-expand').click();
    await clamped(selector, lines);
  }
  assert.equal(await L(summary).textContent(), excerpt);
  await checkBounds(page);

  await page.evaluate(() => {
    const { api } = window.test;
    api.update({ view: 'layers', project: null, materials: [], runs: [],
      cards: [{ id: 'brief', kind: 'lesson', title: '补偿', excerpt: '短摘要', body: '完整正文另含测试条件' }] });
    api.focus('brief');
  });
  assert.equal(await derivation.isVisible(), false);
  await L('.ck-detail [data-ck=trace]').click();
  assert.equal(await L('.ck-inspector h3 + .ck-expand').isVisible(), false);
  assert.equal(await L(summary).textContent(), '短摘要');
  await expand(L(summary + ' + .ck-expand'), '展开全文');
  assert.equal(await L(summary).textContent(), '完整正文另含测试条件');

  const cluster = '👩🏽‍🔧';
  await page.evaluate((code) => window.test.api.update({ cards: [{ id: 'brief', code, title: '字素' }] }), cluster.repeat(40));
  const fitted = await L('.ck-node[data-id=brief] text').first().textContent();
  assert.match(fitted, new RegExp('^(?:' + cluster + ')+…$'), 'truncation preserves complete graphemes');
}

async function graphTest(page) {
  const L = (selector) => page.locator(selector);
  const node = (id) => L('.ck-node[data-id="' + id + '"]');
  const branch = (key) => L('.ck-branch[data-branch="' + key + '"]');
  const center = () => L('.ck-node[data-hop="0"]').getAttribute('data-id');
  const back = L('[data-ck=back]');
  await L('[data-ck-view=evolution]').click();
  assert.equal(await L('svg.ck-graph').count(), 1);
  assert.equal(await center(), 'R3');
  assert.equal(await back.isDisabled(), true);
  assert.equal(await node('k3').getAttribute('data-side'), 'left');
  assert.equal(await node('M3').getAttribute('data-side'), 'right');
  assert.equal(await node('DMD1').getAttribute('data-hop'), '2');
  assert.equal(await node('k7').getAttribute('data-hop'), '2');
  assert.equal(await node('k12').count(), 0);
  assert.equal(await node('k20').count(), 0);
  assert.equal(await L('.ck-node:not([data-hop="0"],[data-hop="1"],[data-hop="2"])').count(), 0);
  assert.equal(await L('.ck-edge[data-kind=maybe][data-from=R3][stroke-dasharray]').count(), 1);
  assert.equal(await L('.ck-node[data-state=potential] rect[stroke-dasharray]').count(), 1);
  assert.match(await L('.ck-map-bar').innerText(), /\+\d+ 个未展开/);
  assert.match(await L('.ck-inspector').innerText(), /等待选择补偿电容/);
  assert.equal(await L('.ck-edge[data-from=M0][data-to=R3]').count(), 1);
  assert.equal(await L('.ck-edge[data-from=M3][data-to=DMD1]').count(), 1);
  await checkBounds(page);
  await checkLayout(page);
  const coords = () => L('.ck-node').evaluateAll((nodes) => nodes.map((n) => [n.dataset.id, n.getAttribute('transform')]));
  const original = await coords();
  await branch('drawings').click();
  assert.equal(await branch('drawings').getAttribute('aria-expanded'), 'false');
  assert.equal(await branch('drawings').getAttribute('data-count'), '6');
  assert.equal(await branch('drawings').locator('[data-badge=draft]').getAttribute('data-count'), '2');
  assert.equal(await branch('drawings').locator('[data-badge=stale]').getAttribute('data-count'), '1');
  assert.equal(await node('M3').count(), 0);
  assert.equal(await node('k7').count(), 0);
  assert.equal(await node('M0').count(), 1);
  await checkLayout(page);
  await node('k3').click();
  assert.equal(await center(), 'k3');
  assert.equal(await L('.ck-trail button').count(), 2);
  assert.equal(await L('.ck-trail [aria-current]').innerText(), 'K003');
  assert.equal(await node('k1').getAttribute('data-hop'), '1');
  assert.equal(await node('k2').getAttribute('data-hop'), '1');
  assert.equal(await node('R3').getAttribute('data-side'), 'right');
  await back.click();
  assert.equal(await center(), 'R3');
  assert.equal(await branch('drawings').getAttribute('aria-expanded'), 'false', 'back restores collapsed state');
  await branch('drawings').click();
  await checkLayout(page);
  assert.deepEqual(await coords(), original, 'deterministic arrangement after restoring a branch');
  await node('M3').click();
  assert.deepEqual(await page.evaluate(() => window.test.calls.at(-1)), ['onInspect', 'M3', null]);
  await L('.ck-rel-links [data-id=M3]').click();
  assert.equal(await center(), 'M3');
  await node('DMD1').click();
  assert.equal(await center(), 'DMD1');
  assert.equal(await node('M4').getAttribute('data-side'), 'right');
  assert.equal(await node('M3').getAttribute('data-side'), 'left');
  assert.equal(await L('.ck-trail button').count(), 3);
  await L('.ck-trail button').first().click();
  assert.equal(await center(), 'R3');
  assert.equal(await L('.ck-trail button').count(), 1);
  await page.evaluate(() => window.test.api.focus('k8'));
  assert.equal(await center(), 'k8');
  assert.equal(await L('.ck-edge[data-kind=invalid][data-from=k9][data-to=k8]').count(), 1);
  assert.equal(await L('.ck-edge[data-kind=invalid][data-from=k8][data-to=R1]').count(), 1);
  assert.equal(await L('.ck-edge[data-kind=invalid][data-from=R1][data-to=k13]').count(), 1);
  assert.equal(await node('k15').getAttribute('data-state'), 'active', 'propagation does not rewrite stored status');
  assert.equal(await L('.ck-node.ck-affected[data-id=k15]').count(), 1);
  await checkLayout(page);
  const stroke = () => L('.ck-edge[data-kind=invalid]').first().getAttribute('stroke');
  const darkRed = await stroke();
  const before = await L('svg.ck-graph .ck-camera').elementHandle();
  await page.evaluate(() => {
    document.documentElement.dataset.theme = 'light';
    window.dispatchEvent(new Event('aw-themechange'));
  });
  assert.equal(await before.evaluate((node) => node.isConnected), false, 'theme change rebuilt SVG');
  assert.notEqual(await stroke(), darkRed);
  const lightRed = await stroke();
  await page.evaluate(() => {
    document.documentElement.style.setProperty('--red', '#a90052');
    window.dispatchEvent(new Event('aw-themechange'));
  });
  assert.equal(await stroke(), '#a90052');
  assert.notEqual(lightRed, '#a90052');
  assert.equal(await center(), 'k8');
  await checkBounds(page);
  await L('[data-ck-lens=current]').click();
  await checkLayout(page);
  assert.equal(await L('.ck-node[data-hop="2"]:not(.ck-affected)').first().getAttribute('opacity'), '0.92');
  const box = await L('.ck-graph').boundingBox();
  const camera = () => L('.ck-camera').getAttribute('transform');
  const initial = await camera();
  const x = box.x + box.width / 2, y = box.y + 20;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 33, y + 18, { steps: 3 });
  await page.mouse.up();
  assert.notEqual(await camera(), initial);
  await page.mouse.wheel(0, -100);
  await page.waitForFunction(() => document.querySelector('[data-ck=reset]').textContent !== '100%');
  await L('[data-ck=reset]').click();
  assert.equal(await camera(), initial);
  await L('.ck-graph').press('+');
  assert.equal(await L('[data-ck=reset]').innerText(), '120%');
  await L('.ck-graph').press('0');
  assert.equal(await camera(), initial);
  for (const reason of ['pointercancel', 'blur']) {
    const result = await L('.ck-graph').evaluate((chart, reason) => {
      const send = (type, pointerId, clientX) => chart.dispatchEvent(new PointerEvent(type, { pointerId, clientX }));
      send('pointerdown', 11, 10);
      send('pointerdown', 12, 100);
      const grabbing = chart.classList.contains('ck-grab');
      if (reason === 'blur') window.dispatchEvent(new Event('blur'));
      else send('pointercancel', 11, 10);
      send('pointermove', 11, 40);
      send('pointermove', 12, 180);
      return [grabbing, chart.classList.contains('ck-grab')];
    }, reason);
    assert.deepEqual(result, [true, false], reason + ' stops a pinch');
    assert.equal(await camera(), initial, 'stale moves ignored after ' + reason);
  }
  await L('[data-ck=fold]').click();
  assert.equal(await L('.ck-node').count(), 1);
  await checkLayout(page);
  await L('[data-ck=fold]').click();
  await checkLayout(page);
  await node('k3').press('Enter');
  assert.equal(await center(), 'k3');
  await page.evaluate(() => window.test.api.setLens('current'));
  for (const [runId, potential] of [['R1', false], ['R2', false], ['R3', true], ['R4', true],
    ['R5', false], ['R6', true], ['R7', false], ['R8', false]]) {
    await page.evaluate((id) => window.test.api.focus(id), runId);
    assert.equal(await node('potential:' + runId).count(), Number(potential), runId + ' extraction state');
  }
  await page.evaluate(() => {
    const { api } = window.test;
    api.setView('layers');
    api.update({ focusRunId: 'R4' });
  });
  assert.equal(await L('.ck-root').getAttribute('data-run'), 'R4');
  assert.equal(await L('.ck-item[data-material=M4]').count(), 1);
  assert.equal(await L('.ck-item[data-material=M3]').count(), 0);
  await checkBounds(page);
}

async function robustness(page) {
  const L = (selector) => page.locator(selector);
  await page.evaluate(() => {
    const { api, snapshot } = window.test;
    const runs = snapshot.runs.filter((r) => r.state !== 'asking');
    api.update({ runs, focusRunId: undefined, materials: [] });
  });
  assert.equal(await L('.ck-root').getAttribute('data-run'), 'R4');
  assert.match(await L('.ck-layer[data-layer=parameter]').innerText(), /参数待载入/);
  await page.evaluate(() => {
    const { api, snapshot } = window.test;
    api.update({ runs: snapshot.runs.filter((r) => r.state !== 'asking' && r.state !== 'running').reverse() });
  });
  assert.equal(await L('.ck-root').getAttribute('data-run'), 'R6');
  await page.evaluate(() => {
    const { api, snapshot } = window.test;
    api.update({ ...snapshot, materials: [] });
    api.focus('parameter:M3:Cc');
    api.update({ materials: snapshot.materials });
  });
  assert.equal(await L('.ck-item[aria-pressed=true]').getAttribute('data-name'), 'Cc');
  await page.evaluate(() => {
    // Both direct parents cite the same draft. Folding either branch alone must
    // keep it visible under the other parent, without a false yellow badge.
    window.test.api.update({
      view: 'evolution', project: null, materials: [], demands: [],
      runs: [{ id: 'shared', state: 'done', steps: [{ id: 's', coreRefs: ['a', 'b'] }] }],
      cards: [
        { id: 'a', kind: 'rule', refs: ['c'] },
        { id: 'b', kind: 'lesson', refs: ['c'] },
        { id: 'c', kind: 'evidence', state: 'draft' },
      ],
    });
  });
  const shared = L('.ck-node[data-id=c]'), goal = L('.ck-branch[data-branch=goal]');
  assert.equal(await shared.count(), 1);
  assert.equal(await shared.getAttribute('data-parent'), 'a');
  await goal.click();
  assert.equal(await shared.getAttribute('data-parent'), 'b');
  assert.equal(await goal.getAttribute('data-count'), '1');
  assert.equal(await goal.locator('[data-badge]').count(), 0);
  await L('.ck-branch[data-branch=evidence]').click();
  assert.equal(await shared.count(), 0);
  assert.equal(await L('.ck-branch [data-badge=draft]').count(), 1);
  await checkLayout(page);
  await page.evaluate(() => {
    const { api } = window.test;
    api.update({ cards: [null, {}, { id: 'card', refs: [null, {}, 'absent'] }], project: null,
      materials: [null, { id: 'M', changes: [null, {}] }], runs: [{ id: 'empty', steps: [null, {}] }], demands: [null] });
    api.setView('evolution');
    api.focus('absent');
    api.update({ cards: [], runs: [], materials: [], demands: [] });
  });
  assert.equal(await L('.ck-node').count(), 0);
  assert.match(await L('.ck-graph').textContent(), /暂无设计演进记录/);
  await page.evaluate(() => window.test.api.update({
    view: 'layers', lens: 'draft',
    cards: Array.from({ length: 201 }, (_, i) => ({ id: 'draft' + i, kind: 'lesson', state: 'draft' })),
  }));
  await L('[data-ck=layer-page]').last().click();
  assert.equal(await L('.ck-item').getAttribute('data-id'), 'draft200');
  await page.evaluate(() => window.test.api.update({ materials: [] }));
  assert.equal(await L('.ck-item').getAttribute('data-id'), 'draft200', 'background update retains the layer page');
  await page.evaluate(() => {
    const { api } = window.test;
    const cards = Array.from({ length: 5000 }, (_, i) => ({
      id: 'c' + i, code: 'C' + i, kind: 'lesson', state: 'active', title: '知识 #' + i,
      refs: i < 2 ? [] : [{ id: 'c0' }],
    }));
    api.update({ cards, runs: [{ id: 'run', state: 'running', steps: [{ id: 'step', coreRefs: ['c0'] }] }],
      view: 'layers', lens: 'current' });
  });
  assert.equal(await L('.ck-item').count(), 1);
  assert.equal(await L('.ck-layer[data-layer=experience] .ck-more').innerText(), '+4999 条未用');
  assert.equal(await L('.ck-library .ck-entry').count(), 200);
  await L('.ck-library [data-ck=page]').last().click();
  assert.equal(await L('.ck-library .ck-entry').first().getAttribute('data-id'), 'c200');
  assert.equal(await L('.ck-library .ck-entry').count(), 200);
  await L('.ck-library input').fill('C4999');
  assert.equal(await L('.ck-library .ck-entry').getAttribute('data-id'), 'c4999');
  await page.evaluate(() => window.test.api.setView('evolution'));
  assert.ok(await L('.ck-node').count() < 50);
  assert.match(await L('.ck-map-bar').innerText(), /\+49\d\d 个未展开/);
  await checkLayout(page);
  await page.evaluate(() => window.test.api.focus('c0'));
  assert.equal(await L('.ck-rel-links [data-ck=focus]').count(), 12);
  assert.ok(await L('.ck-node').count() < 50);
  await L('[data-ck=relation-page]').last().click();
  assert.equal(await L('.ck-rel-links [data-ck=focus]').first().getAttribute('data-id'), 'c14');
  await L('[data-ck=back]').click();
  await checkLayout(page);
  await checkBounds(page);
  await page.evaluate(() => {
    document.querySelector('#host').style.width = '320px';
  });
  await page.waitForFunction(() => document.querySelector('.ck-camera').getAttribute('transform').startsWith('translate(160 '));
  await checkLayout(page);
  await checkBounds(page);
  await L('.ck-close[data-do=closeDrawer]').click();
  assert.deepEqual(await page.evaluate(() => window.test.calls.at(-1)), ['onClose']);
  const before = await page.evaluate(() => window.test.resources());
  assert.equal(before.observers, 1);
  assert.equal(before.events.filter((v) => v === 'aw-themechange').length, 1);
  const after = await page.evaluate(() => {
    const { api, resources, snapshot } = window.test;
    api.focus('c0');
    api.destroy();
    api.destroy();
    api.setView('layers');
    api.setLens('draft');
    api.update(snapshot);
    api.focus('k1');
    window.dispatchEvent(new Event('aw-themechange'));
    const host = document.querySelector('#host');
    const first = CoreKnowledge.open(host);
    const second = CoreKnowledge.open(host, { view: 'evolution', ...snapshot });
    first.destroy();
    const mounts = host.querySelectorAll('.ck-root').length;
    second.destroy();
    return { mounts, children: host.childElementCount, ...resources() };
  });
  assert.deepEqual(after, { mounts: 1, children: 0, observers: 0, events: [] });
  for (const phase of ['observe', 'update', 'updateWithoutObserver']) {
    const failed = await page.evaluate((phase) => {
      const host = document.querySelector('#host'), Observer = window.ResizeObserver;
      try {
        if (phase === 'observe') window.ResizeObserver = class extends Observer {
          observe(node) {
            super.observe(node);
            if (node.matches('.ck-root')) throw new Error(phase);
          }
        };
        if (phase === 'updateWithoutObserver') window.ResizeObserver = undefined;
        CoreKnowledge.open(host, phase === 'observe' ? {} : { get cards() { throw new Error(phase); } });
      } catch (err) {
        return { error: err.message, children: host.childElementCount, ...window.test.resources() };
      } finally {
        window.ResizeObserver = Observer;
      }
    }, phase);
    assert.deepEqual(failed, { error: phase, children: 0, observers: 0, events: [] });
  }
}

async function main() {
  const errors = [];
  const browser = await pw.chromium.launch({ headless: true, channel: process.env.AW_CHANNEL || 'chrome' });
  try {
    for (const width of [360, 1440]) {
      const page = await loadPage(browser, width, errors);
      try {
        await layersTest(page);
        await graphTest(page);
        await robustness(page);
        assert.deepEqual(errors, []);
        console.log('PASS knowledge drawer at ' + width + 'px · 48 cards, 8 runs, 4 materials, 5000-card paging and teardown');
      } finally {
        await page.close();
      }
    }
    const library = await loadPage(browser, 1440, errors);
    try {
      await libraryTest(library);
      assert.deepEqual(errors, []);
      console.log('PASS knowledge drawer · K001/M001 ownership in layers, details and SVG at 320–1920px, both themes');
    } finally {
      await library.close();
    }
    const page = await loadPage(browser, 1440, errors);
    try {
      await longContentTest(page);
      assert.deepEqual(errors, []);
      console.log('PASS knowledge drawer at 320–1920px · arrow centers, SVG text, long content, search and relation paging');
    } finally {
      await page.close();
    }
  } finally {
    await browser.close();
    if (errors.length) console.error(errors);
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
