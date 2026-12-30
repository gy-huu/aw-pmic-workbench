/**
 * Local-only, synthetic coordinate tests for the independent viewer.
 * No server, design file, platform integration or remote asset is involved.
 */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const data = {
  schema: 'aw.design.geometry.v1',
  title: '隔离几何 · 合成样本',
  unit: 'µm',
  schematic: {
    bbox: [0, 0, 100, 60],
    instances: [
      {
        id: 'res',
        name: 'R1',
        master: 'fixtureResistor',
        orient: 'R0',
        bbox: [28, 34, 56, 46],
        params: { R: '2 kΩ', fixture: '<img src=x onerror="window.changed=true">' },
        pins: [
          { name: 'P', net: 'IN', x: 28, y: 40 },
          { name: 'N', net: 'OUT', x: 56, y: 40 },
        ],
        shapes: [
          {
            id: 'zig',
            type: 'line',
            layer: 'symbol',
            purpose: 'drawing',
            points: [
              [28, 40],
              [32, 40],
              [34, 44],
              [38, 36],
              [42, 44],
              [46, 36],
              [50, 44],
              [52, 40],
              [56, 40],
            ],
          },
          { id: 'res-name', type: 'label', layer: 'annotation', at: [33, 48], text: 'R1   2 kΩ' },
        ],
      },
      {
        id: 'cap',
        name: 'C1',
        master: 'fixtureCapacitor',
        orient: 'R90',
        bbox: [65, 10, 79, 34],
        pins: [
          { name: 'P', net: 'OUT', x: 72, y: 34 },
          { name: 'N', net: 'RET', x: 72, y: 10 },
        ],
        params: { C: '5 pF' },
        shapes: [
          {
            id: 'top',
            type: 'line',
            layer: 'symbol',
            purpose: 'drawing',
            points: [
              [65, 24],
              [79, 24],
            ],
          },
          {
            id: 'bot',
            type: 'line',
            layer: 'symbol',
            purpose: 'drawing',
            points: [
              [65, 21],
              [79, 21],
            ],
          },
          {
            id: 'cap-up',
            type: 'line',
            layer: 'symbol',
            purpose: 'drawing',
            points: [
              [72, 24],
              [72, 34],
            ],
          },
          {
            id: 'cap-down',
            type: 'line',
            layer: 'symbol',
            purpose: 'drawing',
            points: [
              [72, 10],
              [72, 21],
            ],
          },
          { id: 'cap-name', type: 'label', layer: 'annotation', at: [81, 22], text: 'C1   5 pF' },
        ],
      },
      {
        id: 'block',
        name: 'X1',
        master: 'fixtureSource',
        orient: 'R0',
        bbox: [3, 8, 22, 49],
        pins: [],
        params: {},
      },
    ],
    shapes: [
      {
        id: 'vin',
        type: 'line',
        layer: 'wire',
        purpose: 'drawing',
        net: 'IN',
        points: [
          [22, 40],
          [28, 40],
        ],
      },
      {
        id: 'out',
        type: 'path',
        layer: 'wire',
        purpose: 'drawing',
        net: 'OUT',
        width: 0.45,
        points: [
          [56, 40],
          [93, 40],
        ],
      },
      {
        id: 'down',
        type: 'line',
        layer: 'wire',
        purpose: 'drawing',
        net: 'OUT',
        points: [
          [72, 40],
          [72, 34],
        ],
      },
      {
        id: 'ret',
        type: 'line',
        layer: 'wire',
        purpose: 'drawing',
        net: 'RET',
        points: [
          [72, 10],
          [72, 6],
          [12, 6],
          [12, 8],
        ],
      },
      { id: 'dot', type: 'ellipse', layer: 'pin', net: 'OUT', bbox: [71, 39, 73, 41] },
      { id: 'out-name', type: 'label', layer: 'annotation', net: 'OUT', at: [82, 43], text: 'OUT' },
    ],
    terminals: [{ name: 'OUT', net: 'OUT', dir: 'output', pins: 1 }],
  },
  layout: {
    bbox: [-50, -30, 50, 30],
    instances: [
      {
        id: 'rect-cell',
        name: 'X2',
        master: 'fixture-device',
        orient: 'MX',
        bbox: [26, -24, 43, -13],
        params: { nf: 2 },
      },
    ],
    shapes: [
      { id: 'upper', type: 'rect', layer: 'M1', purpose: 'drawing', net: 'A', bbox: [-40, 15, 20, 25] },
      { id: 'via', type: 'rect', layer: 'VIA1', purpose: 'drawing', net: 'A', bbox: [-5, 17, 2, 23] },
      {
        id: 'route',
        type: 'path',
        layer: 'M2',
        purpose: 'drawing',
        net: 'A',
        width: 4,
        points: [
          [-2, 20],
          [-2, 4],
          [32, 4],
          [32, -7],
        ],
      },
      {
        id: 'poly',
        type: 'polygon',
        layer: 'POLY',
        purpose: 'drawing',
        points: [
          [-42, -20],
          [-20, -20],
          [-20, -8],
          [-28, 0],
          [-42, -8],
        ],
      },
      { id: 'ring', type: 'ellipse', layer: 'M3', purpose: 'drawing', bbox: [2, -21, 15, -7] },
      { id: 'name', type: 'label', layer: 'pin', purpose: 'label', net: 'A', text: 'NET A', at: [22, 20] },
      { id: 'invalid', type: 'line', layer: 'M1', points: [[1, 2]] },
    ],
    terminals: [],
  },
  warnings: ['仅为自造数据 · <script>window.changed=true</script>'],
};
const source = (name) => fs.readFileSync(path.join(__dirname, '..', 'design_view.' + name), 'utf8');
async function check(browser) {
  const context = await browser.newContext({
    offline: true,
    viewport: { width: 1580, height: 900 },
    deviceScaleFactor: 2,
  });
  const page = await context.newPage();
  const faults = [];
  page.setDefaultTimeout(4600);
  page.on('pageerror', (e) => faults.push(e.message));
  await page.route('**/*', (route) => {
    faults.push('network request');
    return route.abort();
  });
  await page.setContent(
    '<!doctype html><html lang="zh-CN"><body style="margin:0;background:#08131f;padding:14px"><main id="mount"></main><div id="second"></div></body></html>',
  );
  await page.addStyleTag({ content: source('css') });
  await page.addScriptTag({ content: source('js') });
  const L = (css) => page.locator('#mount ' + css),
    button = (key) => L('[data-dv-action="' + key + '"]');
  const settle = () =>
    page.evaluate(
      () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
    );
  const snap = async (name) => {
    if (process.env.AW_GEOMETRY_SHOT === name)
      console.log('SCREEN ' + (await L('.dv-root').screenshot({ scale: 'css' })).toString('base64'));
  };
  await page.evaluate((input) => {
    window.data = input;
    window.changes = [];
    window.measures = [];
    // Observe only this synthetic drawing's last paint, including actual canvas captions.
    const drawing = CanvasRenderingContext2D.prototype;
    const clear = drawing.fillRect, paint = drawing.fillText;
    drawing.fillRect = function (x, y, w, h) {
      if (!x && !y && w > 100 && h > 100) window.painted = [];
      return clear.apply(this, arguments);
    };
    drawing.fillText = function (line, x, y) {
      window.painted.push({ line, x, y, w: this.measureText(line).width });
      return paint.apply(this, arguments);
    };
    window.api = DesignView.mount(document.querySelector('#mount'), input, {
      onSelect: (obj, meta) => window.changes.push({ id: obj?.id || null, ...meta }),
      onMeasure: (measurement) => window.measures.push(measurement),
    });
  }, data);
  const width = async (w) => {
    await page.evaluate((w) => (document.querySelector('#mount').style.width = w + 'px'), w);
    await settle();
    const over = await page.evaluate(() =>
      [
        ...document.querySelectorAll(
          '#mount, #mount .dv-root, #mount .dv-panel, #mount .dv-aside, #mount .dv-stage',
        ),
      ]
        .filter((e) => e.scrollWidth > e.clientWidth + 1)
        .map((e) => e.className),
    );
    assert.deepEqual(over, [], w + 'px horizontal overflow ' + over.join(','));
  };
  const last = () => page.evaluate(() => window.changes.at(-1));
  const canvas = L('.dv-canvas');
  const trackPointer = () => canvas.evaluate((c) => {
    c.addEventListener('pointerdown', (e) => { window.pointerId = e.pointerId; }, { once: true });
  });
  const interrupt = (type) => canvas.evaluate((c, type) => {
    if (type === 'blur') window.dispatchEvent(new Event(type));
    else c.dispatchEvent(new PointerEvent(type, { pointerId: window.pointerId }));
    return !c.hasPointerCapture(window.pointerId);
  }, type);
  const native = async (a, b) => {
    const box = await canvas.boundingBox();
    const k = Math.min((box.width - 108) / 100, (box.height - 80) / 60);
    return { x: box.width / 2 + 16 + a * k, y: box.height / 2 + 6 - b * k };
  };
  await width(1150);
  await snap('schematic');
  const captions = async () => {
    await settle();
    return page.evaluate(() => window.painted.map(({ line }) => line));
  };
  const initial = await captions();
  for (const label of ['R1', 'fixtureResistor', 'R=2 kΩ', 'C1', 'fixtureCapacitor', 'C=5 pF', 'fixtureSource'])
    assert(initial.includes(label), 'missing caption ' + label);
  assert(!initial.includes('N · OUT'));
  await button('layers').click();
  const toggle = (name) => L('.dv-layer').filter({ hasText: name }).locator('input');
  await toggle('主单元与关键参数').uncheck();
  assert(!(await captions()).includes('fixtureResistor'));
  assert((await captions()).includes('R1'));
  await toggle('主单元与关键参数').check();
  await button('objects').click();
  assert.match(await L('.dv-extent').innerText(), /100.*60.*µm/);
  assert.match(await L('.dv-warnings').innerText(), /1 个实例未展开/);
  await L('.dv-search').fill('R1');
  await L('.dv-items [data-dv-action=locate]').first().click();
  assert.equal((await last()).id, 'res');
  assert.match(await L('.dv-panel').innerText(), /2 kΩ/);
  assert.equal(await L(':is(img,script)').count(), 0);
  assert.equal(await page.evaluate(() => window.changed), undefined);
  await button('fit').click();
  await L('.dv-attributes button').first().press('Enter');
  await settle();
  assert.notEqual(await L('.dv-zoom').innerText(), '100%');
  await L('[data-dv-pin="1"]').click();
  assert.equal((await last()).net, 'OUT');
  assert.match(await L('.dv-netName').innerText(), /OUT/);
  assert((await captions()).includes('N · OUT'));
  await button('layers').click();
  await toggle('引脚名与网名').uncheck();
  assert(!(await captions()).includes('N · OUT'));
  await toggle('引脚名与网名').check();
  await button('info').click();
  await snap('parameters');
  await L('.dv-terms summary').click();
  await L('[data-dv-action=netPin]').last().click();
  assert.deepEqual(await last(), { id: 'cap', mode: 'schematic', net: 'OUT', kind: 'instance', pin: 'P' });
  await button('noNet').click();
  assert.equal(await L('.dv-netName').count(), 0);
  await button('layout').click();
  await settle();
  await snap('layout');
  await L('.dv-search').press('m');
  assert.equal(await button('measure').getAttribute('aria-pressed'), 'false');
  await L('.dv-search').clear();
  const prior = await last();
  await canvas.press('m');
  assert.equal(await button('measure').getAttribute('aria-pressed'), 'true');
  const readout = L('.dv-measure');
  assert.match(await readout.innerText(), /起点/);
  const positions = [{ x: 200, y: 200 }, { x: 380, y: 80 }];
  for (const preview of [false, true]) {
    await canvas.click({ position: positions[0] });
    assert.match(await readout.innerText(), /点击终点 · Esc 清除/);
    if (preview) {
      await canvas.hover({ position: positions[1] });
      await settle();
      assert.match(await readout.innerText(), /点击终点固定 · Esc 清除/);
      assert.equal(await L('.dv-distance').count(), 4);
    }
    await canvas.press('Escape');
    await canvas.hover({ position: { x: 240, y: 250 } });
    await settle();
    assert.equal(await button('measure').getAttribute('aria-pressed'), 'true');
    assert(await readout.isVisible());
    assert.match(await readout.innerText(), /点击起点与终点 · Esc 退出/);
    assert.equal(await L('.dv-distance').count(), 0);
    await canvas.press('Escape');
    assert.equal(await button('measure').getAttribute('aria-pressed'), 'false');
    assert(await readout.isHidden());
    assert.deepEqual(await last(), prior);
    await canvas.press('m');
  }
  const camera = () => page.evaluate(() => window.api.view());
  for (const type of ['pointercancel', 'blur']) {
    await canvas.click({ position: positions[0] });
    await canvas.hover({ position: positions[1] });
    await settle();
    assert.equal(await L('.dv-distance').count(), 4);
    const before = await camera();
    await trackPointer();
    await page.mouse.down();
    assert(await interrupt(type), type + ' must release the mouse');
    await canvas.hover({ position: positions[0] });
    await page.mouse.up();
    await settle();
    assert.deepEqual(await camera(), before, type + ' must stop panning');
    assert.match(await readout.innerText(), /点击起点与终点 · Esc 退出/);
    assert.equal(await L('.dv-distance').count(), 0);
    assert.deepEqual(await last(), prior);
  }
  for (const position of positions) await canvas.click({ position });
  await settle();
  const display = await readout.innerText();
  assert.match(display, /ΔX.*µm[\s\S]*ΔY.*µm[\s\S]*直线 D.*µm[\s\S]*曼哈顿.*µm/);
  await interrupt('blur');
  assert.equal(await readout.innerText(), display, 'blur must keep a completed ruler');
  const measured = await L('.dv-distance').allTextContents();
  assert.equal(await page.evaluate(() => measures.at(-1).mode), 'layout');
  const [dx, dy, dist, manhattan] = measured.map((v) => parseFloat(v.match(/-?[0-9.]+/)[0]));
  const [sx, sy] = await canvas.evaluate((c) => {
    const r = c.getBoundingClientRect();
    const k = Math.min((c.clientWidth - 108) / 100, (c.clientHeight - 80) / 60);
    return [c.clientWidth / r.width / k, c.clientHeight / r.height / k];
  });
  assert(Math.abs(dx - 180 * sx) < 1e-5 && Math.abs(dy - 120 * sy) < 1e-5);
  assert(Math.abs(dist - Math.hypot(dx, dy)) < 1e-5 && Math.abs(manhattan - dx - dy) < 1e-5);
  await snap('measure');
  await button('in').click();
  await canvas.press('ArrowRight');
  await settle();
  assert.equal(await readout.innerText(), display);
  await canvas.press('Home');
  await canvas.click({ position: positions[1] });
  assert.equal(await page.evaluate(() => measures.at(-1)), null, 'starting over must clear the completed ruler');
  await canvas.click({ position: positions[0] });
  await settle();
  assert.match(await readout.innerText(), /ΔX -[\s\S]*ΔY -/);
  await canvas.press('Escape');
  assert.equal(await page.evaluate(() => measures.at(-1)), null, 'Escape must invalidate the old endpoints');
  assert(await readout.isHidden());
  assert.deepEqual(await last(), prior);
  await button('measure').click();
  await button('schematic').click();
  assert(await readout.isHidden());
  await button('layout').click();
  assert.equal(await button('measure').getAttribute('aria-pressed'), 'false');
  console.log('PASS native units, signed two-point measurement, pan/zoom, repeat, keyboard and view reset.');
  assert.match(await L('.dv-warnings').innerText(), /格式不完整/);
  const up = await native(-25, 20);
  await canvas.click({ position: up });
  assert.deepEqual(await last(), { id: 'upper', mode: 'layout', net: 'A', kind: 'rect' });
  const baseline = await native(-25, -23);
  await canvas.click({ position: baseline });
  assert.equal((await last()).id, null);
  await canvas.click({ position: await native(-32, -14) });
  assert.equal((await last()).id, 'poly');
  await canvas.click({ position: await native(8, -14) });
  assert.equal((await last()).id, 'ring');
  await canvas.click({ position: await native(14, 4) });
  assert.equal((await last()).id, 'route');
  await canvas.click({ position: await native(36, -18) });
  assert.equal((await last()).id, 'rect-cell');
  assert.match(await L('.dv-panel').innerText(), /虚线框/);
  await button('layers').click();
  await L('input[data-dv-layer="0"]').uncheck();
  await canvas.click({ position: up });
  assert.equal((await last()).id, null);
  assert(await page.evaluate(() => window.api.select('upper')));
  await button('layers').click();
  assert(await L('input[data-dv-layer="0"]').isChecked());
  await button('none').click();
  assert.equal(await L('[data-dv-layer]:checked').count(), 0);
  await button('all').click();
  assert.equal(await L('[data-dv-layer]:checked').count(), 6);
  await canvas.press('Home');
  await settle();
  const r = await canvas.boundingBox();
  await page.mouse.move(r.x + up.x, r.y + up.y);
  const start = await L('.dv-cursor').innerText();
  await page.mouse.wheel(0, -100);
  await page.waitForFunction(() => document.querySelector('.dv-zoom').textContent !== '100%');
  await page.mouse.down();
  await page.mouse.move(r.x + up.x + 36, r.y + up.y + 24, { steps: 3 });
  await page.mouse.up();
  await page.mouse.move(r.x + up.x, r.y + up.y);
  assert.notEqual(start, await L('.dv-cursor').innerText());
  await canvas.press('Home');
  await settle();
  assert.equal(await L('.dv-zoom').innerText(), '100%');
  assert(await page.evaluate(() => window.api.select('res')));
  assert.equal(await button('schematic').getAttribute('aria-pressed'), 'true');
  assert.equal(await page.evaluate(() => window.api.select('not-found')), false);
  for (const w of [1500, 1110, 750, 490, 320]) {
    await width(w);
    assert(
      await canvas.evaluate((c) => {
        const ctx = c.getContext('2d'),
          pixels = ctx.getImageData(0, 0, c.width, c.height).data;
        let left = c.width,
          right = 0;
        for (let pos = 0; pos < pixels.length; pos += 4) {
          if (pixels[pos + 1] < 227 || pixels[pos + 2] < 160 || pixels[pos] > 125) continue;
          const x = (pos / 4) % c.width;
          left = Math.min(left, x);
          right = Math.max(right, x);
        }
        return right > left && left > 10 && right < c.width - 10;
      }),
      'selected instance was clipped ' + w,
    );
    if (w === 750 || w === 320) await snap('width' + w);
  }
  // Deliberately synthetic boundary case. Two instances have named but unplaced
  // pins, the other five are symbols with no pin list. Names alone imply nothing.
  const nets = ['N-A', 'N-B', 'N-C', 'REF', 'BIAS'];
  const parts = [
    {
      id: 'multi-a',
      name: 'A1',
      master: 'fixture-with-six',
      orient: 'R0',
      bbox: [12, 17, 33, 45],
      params: {
        comment: 'demo',
        fingers: '8',
        m: '2',
        l: '0.32u',
        w: 0.0000025,
        other: '<img src=x onerror="window.changed=true">',
      },
      pins: ['N-A', 'N-B', 'N-C', 'REF', 'BIAS', 'REF'].map((net, i) => ({
        name: 'P' + i,
        net,
        x: null,
        y: null,
      })),
    },
    {
      id: 'multi-b',
      name: 'A2',
      master: 'fixture-with-seven',
      orient: 'R90',
      bbox: [42, 13, 65, 45],
      params: { W: '1.0u', L: '.5u', m: 3 },
      pins: ['N-B', 'N-C', 'REF', 'BIAS', 'N-A', 'N-B', 'REF'].map((net, i) => ({
        name: 'Q' + i,
        net,
        x: null,
        y: null,
      })),
    },
    ...nets.map((name, i) => ({
      id: 'symbol-' + i,
      name,
      master: 'fixture-port-shape',
      bbox: [80, i * 9, 84, i * 9 + 5],
      shapes: [
        {
          id: 'box-' + i,
          type: 'rect',
          bbox: [80, i * 9, 84, i * 9 + 5],
          layer: 'drawing',
          purpose: 'symbol',
        },
      ],
    })),
  ];
  parts.unshift(parts.pop()); // A symbol precedes all real devices in the supplied order.
  const sourceData = {
    schema: 'aw.design.geometry.v1',
    title: '连接矩阵 · 隔离数据',
    unit: 'µm',
    schematic: {
      bbox: [0, 0, 100, 60],
      instances: parts,
      shapes: [],
      terminals: nets.map((net, i) => ({ name: 'T' + i, dir: i % 2 ? 'input' : 'output', net, pins: 1 })),
    },
    layout: {
      bbox: [0, 0, 10, 10],
      instances: [],
      shapes: [
        { id: 'raw-layer', type: 'rect', bbox: [1, 1, 4, 4], layer: 0, purpose: 0 },
        { id: 'named-purpose', type: 'rect', bbox: [5, 5, 7, 7], layer: 73, purpose: 'drawing' },
        { id: 'missing-layer', type: 'rect', bbox: [2, 5, 4, 7] },
      ],
    },
    warnings: ['合成检查 · 不含工程数据'],
  };
  await width(1220);
  await page.evaluate((input) => {
    window.api = DesignView.mount(document.querySelector('#mount'), input, {
      mode: 'topology',
      onSelect: (obj, meta) => window.changes.push({ id: obj?.id || null, ...meta }),
    });
  }, sourceData);
  await settle();
  assert(await canvas.isHidden());
  assert.match(await L('.dv-topology').innerText(), /按网名整理，非原生坐标/);
  assert.match(await L('.dv-topology').innerText(), /13 个引脚缺少原生坐标/);
  assert.equal(await L('.dv-deviceRow').count(), 18);
  assert.equal(await L('.dv-terminalRow').count(), 5);
  assert.equal(await L('.dv-deviceRow [data-dv-action="junction"]').count(), 13);
  assert.equal(await L('.dv-noPins').count(), 5);
  const matrix = await L('.dv-matrix tbody tr').evaluateAll((rows) =>
    rows.map((r) => r.querySelector('.dv-noPins') ? 'absent' : r.classList.contains('dv-terminalRow') ? 'terminal' : 'pin'),
  );
  assert.deepEqual(matrix, [...Array(13).fill('pin'), ...Array(5).fill('terminal'), ...Array(5).fill('absent')]);
  assert(await button('measure').isHidden());
  assert.deepEqual(await L('.dv-netHeader').allTextContents(), nets);
  await L('.dv-search').fill('q6');
  assert.deepEqual(await L('.dv-items .dv-name').allTextContents(), ['A2']);
  await L('.dv-search').fill('ref');
  assert.deepEqual(await L('.dv-items .dv-name').allTextContents(), ['A1', 'A2', 'REF']);
  await L('.dv-search').clear();
  const junction = L('[data-dv-device="multi-a"][data-dv-port="P2"]');
  await junction.press('Enter');
  assert.deepEqual(await last(), {
    id: 'multi-a',
    kind: 'instance',
    pin: 'P2',
    net: 'N-C',
    mode: 'topology',
  });
  assert.equal(await L('.dv-netHeader.dv-netOn').innerText(), 'N-C');
  assert.equal(await L('tr.dv-pinOn').count(), 1);
  assert.equal(await L('[data-dv-action=junction].dv-netOn').count(), 3);
  assert.match(await L('.dv-pinInfo').innerText(), /未提供原生坐标/);
  assert.deepEqual((await L('.dv-attributes .dv-btn small').allTextContents()).slice(0, 4), [
    'w',
    'l',
    'm',
    'fingers',
  ]);
  assert.deepEqual((await L('.dv-attributes .dv-btn b').allTextContents()).slice(0, 4), [
    '0.0000025',
    '0.32u',
    '2',
    '8',
  ]);
  await snap('matrix');
  await width(750);
  await snap('matrix750');
  await width(320);
  await snap('matrix320');
  await width(1280);
  await L('.dv-attributes .dv-btn').first().click();
  assert.equal(await button('schematic').getAttribute('aria-pressed'), 'true');
  assert(await canvas.isVisible());
  assert.match(await L('.dv-warnings').innerText(), /13 个引脚缺少坐标/);
  const deviceText = (await captions()).join(' ');
  assert.match(deviceText, /fixture-with-six/);
  assert.match(deviceText, /W=0\.0000025.*L=0\.32u.*M=2.*fingers=8/);
  assert.doesNotMatch(deviceText, /P\d · |Q\d · |fixture-with-seven.*Q\d/);
  await snap('device');
  await button('topology').click();
  await L('.dv-netHeader [data-dv-network="REF"]').click();
  assert.equal(await L('[data-dv-action=junction].dv-netOn').count(), 5);
  assert.match(await L('.dv-panel').innerText(), /4 个引脚/);
  assert.deepEqual(await L('.dv-panel [data-dv-action=netPin]').evaluateAll((pins) =>
    pins.map((b) => Number(b.dataset.dvPin))), [3, 5, 2, 6]);
  await L('.dv-terminalRow [data-dv-action="junction"]').first().click();
  assert.equal((await last()).kind, 'terminal');
  assert.equal((await last()).net, 'N-A');
  await button('pinmap').click();
  const wire = L('.dv-wireNet').first();
  const wireStyle = () => wire.evaluate((button) => {
    const style = getComputedStyle(button);
    const probe = document.createElement('span');
    probe.style.color = 'var(--signal)';
    button.append(probe);
    const signal = getComputedStyle(probe).color;
    probe.remove();
    return style.color === signal && style.borderTopColor === signal &&
      style.fontFamily.includes('Consolas') && style.paddingLeft === '6px';
  });
  assert(await wireStyle(), 'wire buttons must use their own signal color and font');
  await wire.click();
  assert(await wireStyle(), 'pressed and hovered wires retain the signal color');
  await button('layout').click();
  await button('layers').click();
  const layers = await L('.dv-panel').innerText();
  assert.match(layers, /层 0 · 用途 0/);
  assert.match(layers, /层 73 · 用途 drawing/);
  assert.match(layers, /未标图层/);
  assert.doesNotMatch(layers, /metal|poly|via/i);
  assert(await page.evaluate(() => window.api.select('raw-layer')));
  assert.deepEqual((await L('.dv-params .dv-value').allTextContents()).slice(2, 4), ['0', '0']);

  const longNet = 'BUS_' + '节点'.repeat(76);
  const longDevice = 'M_' + 'stage'.repeat(40);
  const longValue = '0.' + '123456789'.repeat(16);
  const pins = Array.from({ length: 15 }, (_, i) => ({ name: 'P' + i, net: i === 14 ? longNet : 'N' + i }));
  const params = { w: longValue, ...Object.fromEntries(pins.map(({ name }) => ['gain' + name, '2'])) };
  const longData = {
    schema: data.schema,
    schematic: {
      bbox: data.schematic.bbox,
      instances: [{ id: 'm', name: longDevice, params, pins }, { id: 'b', name: 'B', pins }],
    },
    layout: {
      bbox: data.schematic.bbox,
      shapes: [
        { id: 'wide', type: 'label', at: [15, 36], text: 'WIDE_' + longNet },
        { id: 'next', type: 'label', at: [58, 36], text: 'NEXT' },
        { id: 'edge', type: 'label', at: [99, 12], text: 'EDGE_' + longDevice },
      ],
    },
  };
  const mountLong = async (mode, anchor) => {
    await page.evaluate(({ input, mode, anchor }) => {
      window.api = DesignView.mount(document.querySelector('#mount'), input, {
        mode, anchor, onSelect: (o) => window.changes.push({ id: o?.id || null }),
      });
    }, { input: longData, mode, anchor });
    await settle();
  };
  await mountLong('layout');
  const painted = (prefix) => page.evaluate((s) => window.painted.find((p) => p.line.startsWith(s)), prefix);
  for (const { id, text, at } of longData.layout.shapes.filter((s) => s.id !== 'next')) {
    const prefix = text.slice(0, 2), label = await painted(prefix);
    assert(label?.line.endsWith('…'), 'expected an ellipsis on ' + id);
    await canvas.click({ position: { x: label.x + label.w + 2, y: label.y - 5 } });
    assert.equal((await last()).id, null, 'blank space past the painted ellipsis must not select ' + id);
    await canvas.click({ position: { x: label.x + 5, y: label.y - 5 } });
    assert.equal((await last()).id, id);
    assert((await L('.dv-params .dv-value').allTextContents()).includes(text));
    await settle();
    const selected = await painted(prefix);
    const limit = id === 'wide' ? (await painted('NEXT')).x : await canvas.evaluate((c) => c.clientWidth);
    assert(selected.line.endsWith('…') && selected.x + selected.w < limit, 'selected label must stay clear');
    if (id === 'edge') {
      // Pan until the visible space is smaller than the usual minimum label width.
      await canvas.evaluate((c, x) => {
        const camera = window.api.view();
        window.api.setView({ ...camera, cx: x - (c.clientWidth / 2 - 23) / camera.scale });
      }, at[0]);
      await settle();
      const edge = await painted('E');
      assert(edge.line.endsWith('…') && edge.x + edge.w < limit, 'keep the rightmost glyph inside the canvas');
      await canvas.click({ position: { x: selected.x + 5, y: selected.y - 5 } });
      assert.equal((await last()).id, null, 'panning must discard the previous hit box');
    }
  }
  console.log('PASS visible canvas label hit boxes, selected label bounds and complete inspector text.');

  const twoLines = async (item, text) => {
    assert.equal(await item.textContent(), text);
    assert.equal(await item.getAttribute('title'), text);
    assert(await item.evaluate((b) => {
      const line = b.firstElementChild || b, lh = parseFloat(getComputedStyle(line).lineHeight);
      return line.clientHeight > lh && line.clientHeight <= 2 * lh + 1 && line.scrollHeight > line.clientHeight;
    }), 'long text must occupy at most two lines');
  };
  const inView = async (target, container) => {
    assert(await target.evaluate((el, selector) => {
      const wrap = el.closest(selector), box = wrap.getBoundingClientRect(), r = el.getBoundingClientRect();
      const top = wrap.querySelector('thead th')?.getBoundingClientRect().bottom ?? box.top;
      const left = wrap.querySelector('.dv-pinHeader')?.getBoundingClientRect().right ?? box.left;
      return wrap.scrollTop > 0 && r.top >= top - 1 && r.left >= left - 1 && r.bottom <= box.top + wrap.clientHeight + 1 &&
        r.right <= box.left + wrap.clientWidth + 1;
    }, container), 'anchor must be visible within ' + container);
  };
  // Place the viewer below the fold to catch accidental scrolling of the review page.
  await page.evaluate(() => { document.querySelector('#mount').style.marginTop = '110vh'; window.scrollTo(0, 0); });
  await mountLong('topology', { mode: 'topology', objectId: 'm', net: longNet, pin: 'P14' });
  assert.equal(await page.evaluate(() => window.scrollY), 0);
  const active = L('[data-dv-action=junction].dv-pinOn.dv-netOn');
  await inView(active, '.dv-matrixWrap');
  const longHeader = L('.dv-netHeader.dv-netOn button');
  await twoLines(longHeader, longNet);
  assert.equal(await longHeader.getAttribute('data-dv-network'), longNet);
  await twoLines(L('.dv-matrixName').first(), longDevice);
  await twoLines(L('.dv-miniParams'), 'w=' + longValue);
  const checkHeader = async () => {
    assert(await L('.dv-matrixWrap').evaluate((wrap) => {
      const height = wrap.querySelector('thead').getBoundingClientRect().height;
      return Math.abs(parseFloat(getComputedStyle(wrap).scrollPaddingTop) - height) < 1;
    }), 'scroll padding must track the sticky header after resize');
  };
  await checkHeader();
  await width(490);
  await checkHeader();
  await active.evaluate((el) => el.scrollIntoView({ block: 'start', inline: 'nearest', container: 'nearest' }));
  await inView(active, '.dv-matrixWrap');
  await mountLong('pinmap', { mode: 'pinmap', objectId: 'm', net: longNet, pin: 'P14' });
  assert.equal(await page.evaluate(() => window.scrollY), 0);
  await inView(L('.dv-wireSide [aria-pressed=true]'), '.dv-pinmap');
  await twoLines(L('.dv-wireLabel .dv-btn').first(), longDevice);
  const chip = L('.dv-wireNet[aria-pressed=true]');
  await twoLines(chip, longNet);
  assert.equal(await chip.getAttribute('data-dv-network'), longNet);
  assert(await L('.dv-wireRow[data-hot=yes] .dv-wireSide').evaluateAll((sides) => sides.every((side) =>
    ['::before', '::after'].every((pseudo) => {
      const s = getComputedStyle(side, pseudo);
      const mid = parseFloat(s.top) + new DOMMatrix(s.transform).m42 + parseFloat(s.height) / 2;
      return Math.abs(mid - side.getBoundingClientRect().height / 2) < 0.05;
    }))), 'line and dot centers must account for the bottom border');
  await mountLong('schematic', { mode: 'schematic', objectId: 'm', parameter: 'gainP14' });
  assert.equal(await page.evaluate(() => window.scrollY), 0);
  await inView(L('.dv-demandParameter'), '.dv-panel');
  await page.evaluate(() => document.querySelector('#mount').style.removeProperty('margin-top'));
  console.log('PASS long network names, sticky headers, wire alignment and local anchor scrolling.');

  // Portable HTML: only the fixed viewer is executable, and embedded JSON cannot
  // terminate its script element even if a label contains an HTML end tag.
  const offline = await context.newPage();
  offline.on('pageerror', (e) => faults.push(e.message));
  await offline.route('**/*', (route) => {
    faults.push('offline document requested network');
    return route.abort();
  });
  sourceData.title = '</script><img src=x onerror="window.inside=true">';
  const safe = JSON.stringify(sourceData)
    .replaceAll('<', '\\u003c')
    .replaceAll('>', '\\u003e')
    .replaceAll('&', '\\u0026');
  await offline.setContent(
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">' +
      "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; base-uri 'none'; form-action 'none'\">" +
      '<style>' +
      source('css') +
      '</style></head><body><main id="drawing"></main>' +
      '<script type="application/json" id="geometry">' +
      safe +
      '</script><script>' +
      source('js') +
      '</script>' +
      '<script>window.api=DesignView.mount(document.getElementById("drawing"),JSON.parse(document.getElementById("geometry").textContent),{mode:"topology"})</script></body></html>',
  );
  assert.equal(await offline.locator('.dv-title').innerText(), sourceData.title);
  assert.equal(await offline.locator('img').count(), 0);
  assert.equal(await offline.locator('.dv-deviceRow [data-dv-action="junction"]').count(), 13);
  assert(await offline.evaluate(() => window.api.select('multi-b')));
  await offline.locator('[data-dv-action=layout]').click();
  const offlineCanvas = offline.locator('.dv-canvas');
  await offlineCanvas.press('m');
  await offlineCanvas.click({ position: { x: 120, y: 80 } });
  await offlineCanvas.click({ position: { x: 200, y: 190 } });
  await offline.locator('.dv-measure').filter({ hasText: '曼哈顿' }).waitFor();
  await offline.close();
  console.log(
    'PASS synthetic 13 unplaced pins, five missing pin lists, five terminals, cross-selection, literal layers and offline HTML.',
  );
  const checked = await page.evaluate(() => {
    const mount = document.querySelector('#mount');
    const prev = window.api;
    const only = { ...window.data, schematic: null };
    const one = DesignView.mount(mount, only, { selectedId: 'ring' });
    const ok =
      !prev.select('res') &&
      mount.querySelectorAll('.dv-root').length === 1 &&
      mount.querySelector('.dv-panel').textContent.includes('ring') &&
      !mount.querySelector('[data-dv-action=schematic]');
    one.fit();
    one.destroy();
    one.destroy();
    const bad = DesignView.mount(mount, { schema: 'unknown', layout: window.data.layout });
    const rejected = !bad.select('ring') && mount.textContent.includes('不支持');
    bad.destroy();
    return ok && rejected && mount.childElementCount === 0;
  });
  assert(checked);
  const recovery = await page.evaluate(() => {
    const host = document.querySelector('#mount'), proto = HTMLCanvasElement.prototype;
    const getContext = proto.getContext;
    let error = '';
    try {
      proto.getContext = () => null;
      DesignView.mount(host, window.data);
    } catch (e) {
      error = e.message;
    } finally {
      proto.getContext = getContext;
    }
    const empty = !host.childElementCount;
    const next = DesignView.mount(host, window.data);
    const ready = next.select('res');
    next.destroy();
    return { error, empty, ready };
  });
  assert.match(recovery.error, /Canvas 2D/);
  assert(recovery.empty && recovery.ready, 'a failed mount must leave the drawing host reusable');
  const cleanup = await page.evaluate(() => {
    const host = document.querySelector('#mount'), signals = [];
    const add = window.addEventListener, observe = ResizeObserver.prototype.observe;
    let failed = false;
    try {
      window.addEventListener = function (type, callback, options) {
        if (type === 'blur') signals.push(options?.signal);
        return add.apply(this, arguments);
      };
      DesignView.mount(host, window.data).destroy();
      ResizeObserver.prototype.observe = () => { throw Error('test observer failure'); };
      DesignView.mount(host, window.data);
    } catch (e) {
      failed = e.message === 'test observer failure';
    } finally {
      window.addEventListener = add;
      ResizeObserver.prototype.observe = observe;
    }
    return failed && !host.childElementCount && signals.length === 2 && signals.every((s) => s?.aborted);
  });
  assert(cleanup, 'destroy and failed mount must both detach window blur');
  // Use different native centres to exercise both compact modes and the bidirectional link.
  for (const [mode, focusId, cx, cy] of [['schematic', 'res', 42, 40], ['layout', 'ring', 8.5, -14]]) {
    await page.evaluate(({ mode, focusId }) => {
      const left = document.querySelector('#mount'), right = document.querySelector('#second');
      left.style.width = right.style.width = '360px';
      const opts = { compact: true, mode, focusId };
      window.a = DesignView.mount(left, data, opts);
      window.b = DesignView.mount(right, data, { ...opts, syncWith: a });
      window.ticks = [0, 0];
      window.off = a.onView(() => ticks[0]++);
      b.onView(() => ticks[1]++);
    }, { mode, focusId });
    await settle();
    const synced = async () => {
      const [a, b] = await page.evaluate(() => [window.a.view(), window.b.view()]);
      assert.deepEqual(a, b);
      return a;
    };
    const start = await synced();
    assert.equal(start.cx, cx);
    assert.equal(start.cy, cy);
    assert.equal(await page.locator('.dv-compact[data-selected-id="' + focusId + '"]').count(), 2);
    assert.equal(await page.locator('.dv-switch:visible, [data-dv-action=measure]:visible').count(), 0);
    assert(await L('.dv-status').isVisible());
    assert(await button('fit').isVisible());
    assert.notEqual(await L('.dv-zoom').innerText(), '100%');
    assert((await canvas.boundingBox()).height >= 220);
    await canvas.press('m');
    assert.equal(await page.locator('.dv-measure:visible').count(), 0);
    await button('in').click();
    assert((await synced()).scale > start.scale);
    assert.deepEqual(await page.evaluate(() => ticks), [1, 1], 'zoom must not feed back');
    await page.locator('#second .dv-canvas').press('ArrowRight');
    assert((await synced()).cx > cx);
    assert.deepEqual(await page.evaluate(() => ticks), [2, 2]);
    const rect = await canvas.boundingBox();
    await page.mouse.move(rect.x + 80, rect.y + 90);
    await page.mouse.down();
    await page.mouse.move(rect.x + 110, rect.y + 130);
    await page.mouse.up();
    assert((await synced()).cy > cy);
    await page.evaluate(() => { off(); b.fit(); });
    const fitted = await synced();
    assert(fitted.scale < start.scale);
    assert.deepEqual(await page.evaluate(() => ticks), [3, 4]);
    assert(!await page.evaluate(() => b.setView({ cx: 3, cy: 2, scale: Infinity })));
    assert(await page.evaluate((v) => b.setView(v), start));
    assert.deepEqual(await synced(), start);
    await page.evaluate(() => {
      document.querySelector('#mount').style.width = document.querySelector('#second').style.width = '285px';
    });
    await settle();
    const small = await synced();
    assert(Math.abs(small.scale / start.scale - (285 - 66) / (360 - 66)) < 0.01, 'resize zoom applied twice');
    const background = () => canvas.evaluate((el) => el.getContext('2d').getImageData(0, 0, 1, 1).data[0]);
    assert(await background() < 90);
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'light';
      window.dispatchEvent(new Event('aw-themechange'));
    });
    await settle();
    assert(await background() > 200, 'light palette was not repainted');
    assert.deepEqual(await synced(), small, 'theme change must not reset the view');
    if (mode === 'layout') {
      await L('.dv-selection').click();
      await button('layers').click();
      const swatches = await L('.dv-layer:has([data-dv-layer]) .dv-chip').evaluateAll((els) =>
        els.map((el) => getComputedStyle(el).backgroundColor));
      assert.equal(new Set(swatches).size, 6, 'light theme layer colors must remain distinct');
    }
    const dead = await page.evaluate((first) => {
      const [gone, kept] = first ? [a, b] : [b, a];
      const view = gone.view();
      gone.destroy();
      kept.fit();
      const detached = !gone.setView(kept.view()) && JSON.stringify(gone.view()) === JSON.stringify(view);
      kept.destroy();
      document.documentElement.dataset.theme = 'dark';
      window.dispatchEvent(new Event('aw-themechange'));
      return detached && !document.querySelector('.dv-root');
    }, mode === 'layout');
    assert(dead, 'destroy in either order must break the link');
  }
  const joined = await page.evaluate(() => {
    const changed = structuredClone(data);
    changed.layout.shapes.find((r) => r.id === 'ring').bbox = [20, -20, 40, -10];
    const opts = { compact: true, mode: 'layout', focusId: 'ring' };
    window.a = DesignView.mount(document.querySelector('#mount'), data, opts);
    window.b = DesignView.mount(document.querySelector('#second'), changed, { ...opts, syncWith: a });
    return [a.view(), b.view()];
  });
  assert.deepEqual(joined[0], joined[1]);
  assert.equal(joined[0].cx, 21);
  assert.equal(joined[0].cy, -14);
  await canvas.scrollIntoViewIfNeeded();
  const area = await canvas.boundingBox();
  const session = await context.newCDPSession(page);
  const gesture = (type, ...xs) => session.send('Input.dispatchTouchEvent', {
    type, touchPoints: xs.map((dx, id) => ({ id, x: area.x + dx, y: area.y + 100 })),
  });
  await gesture('touchStart', 100, 160);
  await gesture('touchMove', 75, 185);
  await gesture('touchEnd');
  const pinched = await page.evaluate(() => [a.view(), b.view()]);
  assert.deepEqual(pinched[0], pinched[1]);
  assert(pinched[0].scale > joined[0].scale);
  for (const type of ['pointercancel', 'blur']) {
    await trackPointer();
    await gesture('touchStart', 100, 160);
    assert(await interrupt(type), type + ' must release a pinch');
    await gesture('touchMove', 70, 190);
    await gesture('touchEnd');
    assert.deepEqual(await page.evaluate(() => [a.view(), b.view()]), pinched,
      type + ' must not leave either finger dragging the linked panes');
  }
  await session.detach();
  assert.deepEqual(await page.evaluate(() => {
    a.select('ring');
    const views = [a.view(), b.view()];
    a.destroy();
    b.destroy();
    return views;
  }), joined, 're-locate should restore the union of both moved boxes');
  console.log('PASS compact focus, shared native viewport, drag/zoom/pinch/resize, theme and two-way disposal.');
  assert.deepEqual(faults, []);
  console.log(
    'PASS synthetic schematic/layout, HiDPI Y-up hit tests, layers, net pins, keyboard parameter location, pan and zoom, isolated data, 320–1500px, disposal.',
  );
  await context.close();
}
(async () => {
  const b = await pw.chromium.launch({ channel: process.env.AW_CHANNEL || 'chrome', headless: true });
  try {
    await check(b);
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
