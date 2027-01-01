/* Read-only native-coordinate viewer. Shapes and instance pins are already in top-view coordinates. */
(() => {
  'use strict';
  const active = new WeakMap();
  const links = new WeakMap();
  const modes = ['schematic', 'layout'];
  const names = {
    schematic: '原理图',
    layout: '版图',
    topology: '连接表',
    pinmap: '网名连线',
    rect: '矩形',
    polygon: '多边形',
    line: '线段',
    ellipse: '椭圆',
    path: '路径',
    label: '文字',
    instance: '实例',
  };
  const palette = Array.from({ length: 8 }, (_, i) => 'layer' + (i + 1));
  const pinLimit = 120;
  const swatch = (key) => 'var(--dv-' + key + ')';
  const str = (v) => (['string', 'number', 'boolean'].includes(typeof v) ? String(v) : '');
  const childId = (owner, id) => owner && id && !id.startsWith(owner + '/') ? owner + '/' + id : id;
  // Ignore blank nets, but preserve exact names for connectivity.
  const netName = (value) => (str(value).trim() ? str(value) : '');
  const fmt = (v) => (Number.isFinite(v) ? String(+v.toPrecision(8)) : '—');
  const point = (p) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite);
  const bounds = (b) => {
    if (!Array.isArray(b) || b.length !== 4 || !b.every(Number.isFinite)) return null;
    const [a, c, d, f] = b;
    if (!Number.isFinite(d - a) || !Number.isFinite(f - c)) return null;
    return [Math.min(a, d), Math.min(c, f), Math.max(a, d), Math.max(c, f)];
  };
  const list = (a) => (Array.isArray(a) ? a : []);
  const searchText = (text) => text.normalize('NFKC').toLowerCase();
  const el = (tag, cls, txt) => {
    const n = document.createElement(tag);
    if (cls) n.className = 'dv-' + cls;
    if (txt != null) n.textContent = str(txt);
    return n;
  };
  const button = (title, op) => {
    const b = el('button', 'btn', title);
    b.type = 'button';
    b.dataset.dvAction = op;
    return b;
  };
  const captionButton = (title, op) => {
    const b = button('', op);
    b.title = title;
    b.append(el('span', 'clamp', title));
    return b;
  };
  // Anchor restoration must never scroll a containing review page or drawer.
  function reveal(scroller, target, top = 0, left = 0) {
    if (!target || !scroller.clientHeight) return;
    const box = scroller.getBoundingClientRect(), item = target.getBoundingClientRect();
    const dx = item.left - box.left - scroller.clientLeft;
    const dy = item.top - box.top - scroller.clientTop;
    const shift = (start, size, inset, extent) =>
      start < inset || size > extent - inset
        ? Math.floor(start - inset)
        : Math.max(0, Math.ceil(start + size - extent));
    scroller.scrollTop += shift(dy, item.height, top, scroller.clientHeight);
    scroller.scrollLeft += shift(dx, item.width, left, scroller.clientWidth);
  }
  function geometry(s) {
    if (!s || typeof s !== 'object') return null;
    const b = bounds(s.bbox);
    if (s.type === 'rect' || s.type === 'ellipse') return b;
    if (s.type === 'label' && point(s.at) && typeof s.text === 'string')
      return b || [s.at[0], s.at[1], s.at[0], s.at[1]];
    if (
      !['polygon', 'path', 'line'].includes(s.type) ||
      !Array.isArray(s.points) ||
      s.points.length < (s.type === 'polygon' ? 3 : 2) ||
      !s.points.every(point)
    )
      return null;
    let x = Infinity,
      y = Infinity,
      r = -Infinity,
      t = -Infinity;
    for (const [a, c] of s.points) {
      x = Math.min(x, a);
      y = Math.min(y, c);
      r = Math.max(r, a);
      t = Math.max(t, c);
    }
    const w = Number.isFinite(s.width) && s.width > 0 ? s.width / 2 : 0;
    return [x - w, y - w, r + w, t + w];
  }
  function color(layer, i) {
    const key = layer.toLowerCase().replace(/[\s_-]/g, '');
    if (/^(wire|drawing|net)$/.test(key)) return 'wire';
    if (/^(poly|po)\d*$/.test(key)) return 'poly';
    if (/^(active|diff|od)$/.test(key)) return 'active';
    if (/^(pin|term|port)$/.test(key)) return 'pin';
    if (/^(via|contact|cut)\d*$/.test(key)) return 'via';
    const metal = key.match(/^(metal|met|m)(\d+)$/);
    return palette[metal ? (Number(metal[2]) + palette.length - 1) % palette.length : i % palette.length];
  }
  const keyParams = ['w', 'l', 'm', 'nf', 'fingers', 'r', 'c', 'mult', 'res', 'cap', 'wf', 'wt'];
  function sortedParams(o) {
    const rank = (s) => {
      const i = keyParams.indexOf(s.toLowerCase());
      return i < 0 ? keyParams.length : i;
    };
    const pairs = Object.entries(o.params || {});
    const known = new Set(pairs.map(([k]) => k.toLowerCase()));
    for (const [k, value] of Object.entries(o)) {
      if (keyParams.includes(k.toLowerCase()) && !known.has(k.toLowerCase()) && str(value))
        pairs.push([k, value]);
    }
    return pairs.sort(([a], [b]) => rank(a) - rank(b));
  }
  function indexView(view) {
    const bbox = bounds(view.bbox),
      rows = [],
      layers = new Map(),
      byId = new Map(),
      legacyIds = new Map(),
      pins = [],
      allPins = [],
      devices = [];
    let invalid = 0,
      unexpanded = 0,
      duplicates = 0;
    function add(o, box, kind, owner) {
      if (!o || !box) {
        invalid++;
        if (!o || kind !== 'instance') return;
      }
      const localId = str(o.id) || str(o.name);
      const id = childId(owner, localId);
      const row = { o, box, kind, id, owner, key: rows.length };
      const fields = [id, owner, o.name, o.master, o.net, o.text, o.layer];
      if (kind === 'instance') for (const pin of list(o.pins)) fields.push(pin?.net, pin?.name);
      row.searchKey = searchText(fields.map(str).join('\0'));
      if (!str(o.id) || byId.has(id)) duplicates++;
      if (id && !byId.has(id)) byId.set(id, row);
      // Older comments stored a child without its instance. Keep the original
      // first match as a fallback, never shadowing a real top-level ID.
      if (owner && id) {
        const bare = id.slice(owner.length + 1);
        if (bare && !legacyIds.has(bare)) legacyIds.set(bare, row);
      }
      if (kind !== 'instance') {
        const name = str(o.layer) || '未标图层',
          purpose = str(o.purpose) || '未标用途';
        const k = JSON.stringify([typeof o.layer, name, typeof o.purpose, purpose]);
        if (!layers.has(k))
          layers.set(k, { name, purpose, color: color(name, layers.size), count: 0, show: true });
        row.layer = layers.get(k);
        row.layer.count++;
      }
      rows.push(row);
      return row;
    }
    for (const o of list(view.shapes)) add(o, geometry(o), o?.type, str(o?.owner));
    const owners = new Set(rows.map((r) => r.owner).filter(Boolean));
    for (const inst of list(view.instances)) {
      const row = add(inst, bounds(inst?.bbox), 'instance', '');
      if (!row) continue;
      row.parameters = sortedParams(inst);
      row.keyParams = row.parameters.filter(([k, value]) => keyParams.includes(k.toLowerCase()) && str(value));
      devices.push(row);
      row.pinEntries = [];
      list(inst.pins).forEach((p, i) => {
        if (!p) return;
        const anchor = { p, row, i };
        row.pinEntries.push(anchor);
        allPins.push(anchor);
        if (point([p.x, p.y])) pins.push(anchor);
      });
      const start = rows.length;
      for (const s of list(inst.shapes)) add(s, geometry(s), s?.type, row.id);
      row.outline = start === rows.length && !owners.has(row.id);
      if (row.outline) unexpanded++;
    }
    return {
      bbox,
      rows,
      layers: [...layers.values()],
      byId,
      lookup: (id) => byId.get(id) || legacyIds.get(id),
      pins,
      allPins,
      devices,
      // Keep row keys in original drawing order, but show instances first in searches.
      searchRows: devices.concat(rows.filter((row) => row.kind !== 'instance')),
      invalid,
      unexpanded,
      duplicates,
      terminals: list(view.terminals).filter(Boolean),
    };
  }

  function mount(container, data, options = {}) {
    if (!container || typeof container.replaceChildren !== 'function') throw Error('请提供几何视图容器。');
    active.get(container)?.destroy();
    const root = el('section', 'root');
    const pmic = document.body.dataset.edition === 'pmic';
    const compact = options.compact === true;
    root.classList.toggle('dv-compact', compact);
    const valid = data?.schema === 'aw.design.geometry.v1';
    const views = new Map();
    const requested = compact && modes.includes(options.mode) ? [options.mode] : modes;
    if (valid) for (const key of requested) if (data[key]) views.set(key, indexView(data[key]));
    const sch = views.get('schematic');
    if (!compact && sch) {
      if (sch.allPins.length && sch.devices.length <= 500 && sch.allPins.length <= 4000) views.set('pinmap', sch);
      views.set('topology', sch);
    }
    const logical = (key) => key === 'topology' || key === 'pinmap';
    const available = [...views.keys()];
    let mode = views.has(options.mode) ? options.mode : available[0];
    let unit = str(data?.unit) || '图纸单位';
    const head = el('div', 'head'),
      title = el('div', 'title', data?.title || '设计几何'),
      switches = el('div', 'switch');
    const zoom = el('span', 'zoom'),
      tools = el('div', 'tools');
    const minus = button('−', 'out'),
      plus = button('＋', 'in'),
      fitBtn = button('适配', 'fit'),
      measureBtn = button('测距', 'measure'),
      asideBtn = button('收起对象栏', 'toggleAside');
    asideBtn.setAttribute('aria-expanded', 'true');
    measureBtn.title = '两点测距 (M) · Esc 清除未完成的起点，否则退出';
    measureBtn.setAttribute('aria-keyshortcuts', 'M');
    minus.setAttribute('aria-label', '缩小');
    plus.setAttribute('aria-label', '放大');
    const tag = el('span', 'badge', '只读');
    for (const code of available) switches.append(button(names[code], code));
    tools.append(minus, zoom, plus, fitBtn);
    if (!compact) {
      tools.append(measureBtn);
      head.append(title, tag, switches);
    }
    head.append(tools);
    if (!compact) head.append(asideBtn);
    const content = el('div', 'content'),
      stage = el('div', 'stage'),
      canvas = el('canvas', 'canvas');
    canvas.tabIndex = 0;
    canvas.setAttribute(
      'aria-label',
      '设计几何。拖动或方向键平移，滚轮或加减键缩放，Home 适配。' +
        (compact ? '' : 'M 切换测距，Esc 清除未完成的起点或退出测距，非测距时清除选择。'),
    );
    const bar = el('div', 'status'),
      extent = el('span', 'extent'),
      cursor = el('span', 'cursor');
    const aside = el('aside', 'aside'),
      tabs = el('div', 'tabs'),
      panel = el('div', 'panel');
    for (const [key, txt] of [
      ['objects', '对象'],
      ['layers', '图层'],
      ['info', '参数'],
    ])
      tabs.append(button(txt, key));
    const labelStatus = el('span', 'dim');
    bar.append(extent, labelStatus, cursor);
    const topo = el('div', 'topology');
    topo.hidden = true;
    const pinmap = el('div', 'pinmap');
    pinmap.hidden = true;
    const readout = el('div', 'measure'),
      measureCard = el('div', 'measureCard'),
      measureTitle = el('strong', 'measureTitle', '两点测距'),
      measureUnit = el('span', 'measureUnit'),
      snapStatus = el('span', 'snapStatus'),
      snapBtn = button('吸附几何点', 'snap'),
      copyBtn = button('复制测距', 'copyMeasure'),
      values = el('div', 'measureValues'),
      hint = el('small', 'measureHint');
    readout.hidden = true;
    readout.setAttribute('aria-label', '原生坐标测距结果');
    snapBtn.setAttribute('aria-pressed', 'false');
    snapBtn.title = '优先吸附附近的顶点、引脚或过孔中心，其次吸附边线';
    measureTitle.append(measureUnit, snapStatus);
    measureCard.append(measureTitle, values, hint);
    // Keep clickable controls in the status bar so the overlay never blocks a measurement.
    readout.append(measureCard, snapBtn, copyBtn);
    stage.append(canvas, bar);
    if (!compact) {
      bar.append(readout);
      stage.append(topo, pinmap);
    }
    aside.append(tabs, panel);
    content.append(stage);
    const summary = el('summary', 'selection');
    if (compact) {
      const more = el('details', 'more');
      more.append(summary, aside);
      content.append(more);
    } else content.append(aside);
    const warnings = el('div', 'warnings');
    root.append(head, content, warnings);
    const ctx = canvas.getContext('2d', { alpha: false });
    if (!ctx) throw Error('无法创建图纸画布，请检查浏览器的 Canvas 2D 支持。');
    const events = new AbortController();
    const on = (target, event, handler, more = {}) =>
      target.addEventListener(event, handler, { ...more, signal: events.signal });
    const colors = {}, labelRects = new Map();
    function theme() {
      const style = getComputedStyle(canvas);
      for (const key of [
        ...palette, 'wire', 'poly', 'active', 'via', 'pin', 'canvas', 'grid', 'accent', 'frame',
        'ink', 'faint', 'mint', 'blue', 'ruler', 'rulerLine', 'axis', 'border',
      ]) colors[key] = style.getPropertyValue('--dv-' + key).trim();
      repaint();
    }
    let tab = 'objects',
      view,
      selected = null,
      net = '',
      grid = true,
      simplifyLabels = true,
      deviceLabels = true,
      pinLabels = true,
      suppressed = 0,
      labelsTaken = new Set(),
      frames = true,
      query = '',
      limit = 60;
    let width = 0,
      height = 0,
      ratio = 1,
      scale = 1,
      base = 1,
      cx = 0,
      cy = 0,
      drag,
      previousHit,
      raf,
      disposed = false,
      observer;
    let measuring = false,
      snapping = false,
      startKind = '',
      startPoint = null,
      endPoint = null,
      previewPoint = null;
    let tracked = null;
    let mapController;
    let topology,
      activePin = null;
    const x = (v) => width / 2 + (v - cx) * scale;
    const y = (v) => height / 2 - (v - cy) * scale;
    const world = (px, py) => [cx + (px - width / 2) / scale, cy - (py - height / 2) / scale];
    const xy = (e) => {
      const r = canvas.getBoundingClientRect();
      return [(e.clientX - r.left) * width / r.width, (e.clientY - r.top) * height / r.height];
    };
    const visible = (r) => !!r.box && (r.layer ? r.layer.show : frames);
    const chosen = (r) => {
      if (compact && selected && mode === 'layout') return r === selected;
      return net ? str(r.o.net) === net :
        r === selected || (r.owner && selected?.kind === 'instance' && r.owner === selected.id);
    };
    // Exchange native centres and pixels per drawing unit, never CSS offsets or fit percentages.
    const listeners = new Set(), peers = new Set();
    const connection = { peers, setView, fitScale, selection: () => selected };
    const camera = () => ({ cx, cy, scale });
    function onView(callback) {
      if (!disposed && typeof callback === 'function') listeners.add(callback);
      return () => listeners.delete(callback);
    }
    function moved() {
      repaint();
      if (disposed || !width || logical(mode) || !(listeners.size || peers.size)) return;
      const snapshot = Object.freeze(camera());
      for (const peer of peers) peer.setView(snapshot);
      for (const listener of listeners) listener(snapshot);
    }
    function setView(v) {
      if (disposed || logical(mode) || !v || ![v.cx, v.cy, v.scale].every(Number.isFinite) || v.scale <= 0)
        return false;
      // Identical native coordinates stop a return notification without rounding or drift.
      // Both panes can resize in the same observer batch. Consume the peer's new
      // size here so its pending callback won't apply a second zoom factor.
      if (!resizeCanvas() && cx === v.cx && cy === v.cy && scale === v.scale) return false;
      tracked = null;
      ({ cx, cy, scale } = v);
      moved();
      return true;
    }
    function syncWith(other) {
      const peer = links.get(other);
      if (!peer) return;
      peers.add(peer);
      peer.peers.add(connection);
      if (tracked) focusBox(tracked, selected);
      else setView(other.view());
    }
    function repaint() {
      if (logical(mode)) return;
      if (!disposed && !raf)
        raf = requestAnimationFrame(() => {
          raf = 0;
          paint();
        });
    }
    function resizeCanvas() {
      if (disposed) return;
      const w = canvas.clientWidth,
        h = canvas.clientHeight,
        dpr = Math.min(2, window.devicePixelRatio || 1);
      if (!w || !h || (w === width && h === height && ratio === dpr)) return;
      width = w;
      height = h;
      ratio = dpr;
      canvas.width = Math.ceil(w * dpr);
      canvas.height = Math.ceil(h * dpr);
      base = fitScale(view?.bbox);
      return true;
    }
    function setSize() {
      const wasFit = scale === base || !width;
      const zoomRatio = scale / base;
      if (!resizeCanvas()) return;
      if (tracked) focusBox(tracked);
      else if (wasFit) fit();
      else {
        scale = base * zoomRatio;
        moved();
      }
    }
    // Explicit workspace toggles consume the new size before the resize observer.
    // Keep the native centre and pixels per unit, even for a panned 100% view.
    function preserveResize() {
      if (!logical(mode) && resizeCanvas()) repaint();
    }
    function fitScale(b) {
      if (!b) return 1;
      const w = b[2] - b[0],
        h = b[3] - b[1];
      const k = Math.min(
        w > 0 ? Math.max(20, width - (compact ? 64 : 108)) / w : Infinity,
        h > 0 ? Math.max(20, height - (compact ? 54 : 80)) / h : Infinity,
      );
      return Number.isFinite(k) && k > 0 ? k : 1;
    }
    function fit() {
      if (disposed) return;
      if (logical(mode)) {
        (mode === 'pinmap' ? mapController : topology)?.reset();
        return;
      }
      tracked = null;
      const b = view?.bbox;
      base = scale = fitScale(b);
      if (b) {
        cx = b[0] + (b[2] - b[0]) / 2 - 16 / scale;
        cy = b[1] + (b[3] - b[1]) / 2 + 6 / scale;
      }
      moved();
    }
    function magnify(factor, px = width / 2, py = height / 2, toX = px, toY = py) {
      tracked = null;
      const p = world(px, py);
      scale = Math.min(base * 512, Math.max(base * 0.15, scale * factor));
      cx = p[0] - (toX - width / 2) / scale;
      cy = p[1] + (toY - height / 2) / scale;
      moved();
    }
    function frame(b) {
      return [x(b[0]), y(b[3]), (b[2] - b[0]) * scale, (b[3] - b[1]) * scale];
    }
    function setMeasure(enabled) {
      releasePointers();
      if (measuring) options.onMeasure?.(null);
      measuring = enabled && !compact && !logical(mode) && !!view?.bbox;
      startPoint = endPoint = previewPoint = null;
      measureBtn.setAttribute('aria-pressed', String(measuring));
      measureBtn.disabled = compact || logical(mode) || !view?.bbox;
      readout.hidden = !measuring;
      values.replaceChildren();
      measureUnit.textContent = unit;
      snapStatus.textContent = '自由';
      copyBtn.disabled = true;
      copyBtn.textContent = '复制测距';
      hint.textContent = measuring ? '点击起点与终点 · Esc 退出' : '';
      readout.classList.remove('dv-right', 'dv-bottom');
      repaint();
    }
    // Compare in native coordinates using a constant pick radius in CSS pixels.
    function rulerTarget(at) {
      const free = { at, kind: '自由' };
      if (!snapping) return free;
      const [px, py] = at, tolerance = 7 / scale;
      let closest;
      function accept(a, b, kind, edge = false) {
        const distance = Math.hypot(px - a, py - b);
        if (!(distance <= tolerance)) return;
        // A nearby vertex or centre takes precedence over sliding along an edge.
        if (closest && !closest.edge && edge) return;
        if (closest?.edge === edge && closest.distance <= distance) return;
        closest = { at: [a, b], kind: '吸附' + kind, edge, distance };
      }
      function segment(ax, ay, bx, by, halfWidth = 0) {
        accept(ax, ay, '顶点');
        accept(bx, by, '顶点');
        const dx = bx - ax, dy = by - ay, length = Math.hypot(dx, dy);
        if (!length) return;
        const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (length * length)));
        const qx = ax + t * dx, qy = ay + t * dy;
        accept(qx, qy, halfWidth ? '中心线' : '边线', true);
        if (halfWidth) {
          const nx = -dy * halfWidth / length, ny = dx * halfWidth / length;
          accept(qx + nx, qy + ny, '边线', true);
          accept(qx - nx, qy - ny, '边线', true);
        }
      }
      if (frames) for (const { p } of view.pins) accept(p.x, p.y, '引脚');
      for (const row of view.rows) {
        if (!visible(row) || row.kind === 'label' || (row.kind === 'instance' && !row.outline && !chosen(row))) continue;
        const [l, b, r, t] = row.box;
        if (px < l - tolerance || px > r + tolerance || py < b - tolerance || py > t + tolerance) continue;
        const mx = (l + r) / 2, my = (b + t) / 2;
        if (row.layer?.color === 'via') accept(mx, my, '过孔中心');
        if (row.kind === 'rect' || row.kind === 'instance') {
          segment(l, b, r, b);
          segment(r, b, r, t);
          segment(r, t, l, t);
          segment(l, t, l, b);
        } else if (row.kind === 'ellipse') {
          const d = Math.hypot((px - mx) / (r - mx), (py - my) / (t - my));
          if (d && Number.isFinite(d)) accept(mx + (px - mx) / d, my + (py - my) / d, '边线', true);
        } else {
          const { points, width } = row.o, polygon = row.kind === 'polygon';
          const half = !polygon && Number.isFinite(width) && width > 0 ? width / 2 : 0;
          for (let i = polygon ? 0 : 1; i < points.length; i++)
            segment(...points[i ? i - 1 : points.length - 1], ...points[i], half);
        }
      }
      return closest || free;
    }
    function measurePoint(px, py) {
      const { at: p, kind } = rulerTarget(world(px, py));
      if (!point(p)) return;
      if (!startPoint || endPoint) {
        if (endPoint) options.onMeasure?.(null);
        startPoint = p;
        startKind = kind;
        snapStatus.textContent = '起点 ' + kind;
        copyBtn.textContent = '复制测距';
        copyBtn.disabled = true;
        endPoint = null;
        values.replaceChildren();
        hint.textContent = '点击终点 · Esc 清除';
      } else {
        endPoint = p;
        snapStatus.textContent = '起点 ' + startKind + ' · 终点 ' + kind;
        updateDistances(p);
        options.onMeasure?.({ mode, x: startPoint[0], y: startPoint[1], x2: p[0], y2: p[1], unit });
      }
      previewPoint = null;
      repaint();
    }
    function updateDistances(end) {
      const dx = end[0] - startPoint[0], dy = end[1] - startPoint[1];
      const results = [
        ['ΔX', dx], ['ΔY', dy], ['直线 D', Math.hypot(dx, dy)], ['曼哈顿', Math.abs(dx) + Math.abs(dy)],
      ];
      values.replaceChildren(...results.map(([label, v]) => el('span', 'distance', label + ' ' + fmt(v) + ' ' + unit)));
      hint.textContent = endPoint ? '再点起点重测 · Esc 退出' : '点击终点固定 · Esc 清除';
      copyBtn.disabled = !endPoint;
    }
    async function copyMeasurement() {
      const end = endPoint;
      if (!end) return;
      const text = [...values.children].map((node) => node.textContent).join(' · ');
      try {
        await navigator.clipboard.writeText(text);
        if (!disposed && endPoint === end) copyBtn.textContent = '已复制';
      } catch {
        if (disposed || endPoint !== end) return;
        // Standalone documents may have no clipboard permission.
        window.getSelection()?.selectAllChildren(values);
        copyBtn.textContent = '已选中，请手动复制';
      }
    }
    function ruler() {
      if (!measuring || (!startPoint && !previewPoint)) return;
      const start = startPoint || previewPoint,
        end = startPoint && (endPoint || previewPoint),
        a = x(start[0]),
        b = y(start[1]),
        c = end ? x(end[0]) : a,
        d = end ? y(end[1]) : b;
      readout.classList.toggle('dv-right', a + c < width);
      readout.classList.toggle('dv-bottom', b + d < height);
      ctx.save();
      ctx.globalAlpha = 1;
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = colors.ruler;
      if (end) {
        if (!endPoint) updateDistances(end);
        ctx.beginPath();
        ctx.setLineDash([3, 4]);
        ctx.moveTo(a, b);
        ctx.lineTo(c, b);
        ctx.lineTo(c, d);
        ctx.stroke();
        ctx.setLineDash([8, 4]);
        ctx.lineWidth = 2;
        ctx.strokeStyle = colors.rulerLine;
        ctx.beginPath();
        ctx.moveTo(a, b);
        ctx.lineTo(c, d);
        ctx.stroke();
      }
      ctx.setLineDash([]);
      for (const [px, py] of end ? [[a, b], [c, d]] : [[a, b]]) {
        ctx.fillStyle = colors.ruler;
        ctx.strokeStyle = colors.canvas;
        ctx.beginPath();
        ctx.arc(px, py, 4.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
      ctx.restore();
    }
    // Native text, device summaries and pin captions share one screen-space collision grid.
    // Only derived captions may try an alternate position. Native anchors never move.
    function reserve(left, top, w, h) {
      if (!simplifyLabels) return true;
      const cells = [];
      const right = Math.min(width, left + w + 2), bottom = Math.min(height, top + h);
      for (let ix = Math.floor(Math.max(0, left) / 6); ix <= Math.floor(right / 6); ix++)
        for (let iy = Math.floor(Math.max(0, top) / 4); iy <= Math.floor(bottom / 4); iy++) {
          const cell = ix + '|' + iy;
          if (labelsTaken.has(cell)) return false;
          cells.push(cell);
        }
      for (const cell of cells) labelsTaken.add(cell);
      return true;
    }
    const typeface = '12px Consolas, monospace';
    function fitText(text, max, limit) {
      if (text.length <= limit && ctx.measureText(text).width <= max) return text;
      if (ctx.measureText('…').width > max) return '';
      // Measure the actual font, including the ellipsis, for mixed-width labels.
      const chars = Array.from(text.slice(0, limit).replace(/[\ud800-\udbff]$/, ''));
      let lo = 0, hi = chars.length;
      while (lo < hi) {
        const mid = Math.ceil((lo + hi) / 2);
        if (ctx.measureText(chars.slice(0, mid).join('') + '…').width <= max) lo = mid;
        else hi = mid - 1;
      }
      return chars.slice(0, lo).join('') + '…';
    }
    function caption(lines, positions) {
      const max = Math.min(300, width - 18);
      if (max < 20) return false;
      let span = 0;
      const rows = lines.map(([text, color, bold]) => {
        const font = (bold ? 'bold ' : '') + typeface;
        ctx.font = font;
        const line = fitText(text, max, 44);
        span = Math.max(span, ctx.measureText(line).width);
        return { line, color, font };
      });
      const h = rows.length * 16;
      for (const [a, b] of positions(span, h)) {
        const left = Math.round(a), top = Math.round(b);
        if (left < 4 || top < 4 || left + span > width - 4 || top + h > height - 4) continue;
        if (!reserve(left - 2, top - 1, span + 4, h + 2)) continue;
        ctx.textAlign = 'left';
        ctx.lineJoin = 'round';
        ctx.strokeStyle = colors.canvas;
        ctx.lineWidth = 3.5;
        rows.forEach(({ line, color, font }, i) => {
          ctx.font = font;
          ctx.fillStyle = color;
          ctx.strokeText(line, left, top + 12 + i * 16);
          ctx.fillText(line, left, top + 12 + i * 16);
        });
        return true;
      }
      return false;
    }
    function deviceCaption(row, hot) {
      const [a, b, w, h] = frame(row.box);
      if (a > width || b > height || a + w < 0 || b + h < 0) return;
      const expanded = hot || scale >= base * 1.8;
      if (!expanded && (w < 34 || h < 16)) return;
      const line = str(row.o.name) || row.id;
      const lines = line ? [[line, hot ? colors.accent : colors.blue, true]] : [];
      if (deviceLabels && (expanded || (w >= 62 && h >= 26))) {
        const master = str(row.o.master);
        if (master && master !== line) lines.push([master, colors.ink]);
        const max = Math.min(width - 18, Math.max(125, Math.min(240, w - 12)));
        let group = '';
        ctx.font = typeface;
        for (const [k, v] of row.keyParams.slice(0, 10)) {
          const key = k.length === 1 ? k.toUpperCase() : k;
          const value = str(v);
          const pair = key + '=' + (value.length > 36 ? value.slice(0, 35) + '…' : value);
          if (group && ctx.measureText(group + '  ' + pair).width > max) {
            lines.push([group, colors.mint]);
            group = '';
          }
          group += (group ? '  ' : '') + pair;
        }
        if (group) lines.push([group, colors.mint]);
      }
      if (!lines.length) return;
      const positions = (span, block) => {
        const left = Math.max(6, a + 6), top = Math.max(6, b + 5);
        const center = Math.min(width - span - 6, Math.max(6, a + (w - span) / 2));
        const inside = left + span < a + w && top + block < b + h
          ? [[left, top], [left, b + h - block - 5]]
          : [];
        const sides = [[a + w + 8, top], [a - span - 8, top]];
        const ends = [[center, b - block - 6], [center, b + h + 6]];
        const outside = h > w ? [...sides, ...ends] : [...ends, ...sides];
        const options = row.outline ? [...inside, ...outside] : [...outside, ...inside];
        return options;
      };
      if (!caption(lines, positions)) {
        if (lines.length > 1) caption(lines.slice(0, 1), positions);
        suppressed++;
      }
    }
    function pinCaption({ p, row }, hot) {
      const px = x(p.x), py = y(p.y);
      if (px < 0 || px > width || py < 0 || py > height) return;
      const line = [str(p.name), str(p.net)].filter(Boolean).join(' · ');
      if (!line) return;
      const leftSide = row.box && p.x < (row.box[0] + row.box[2]) / 2;
      const placed = caption([[line, hot ? colors.rulerLine : colors.pin, hot]], (span) => {
        const sides = [px + 8, px - span - 8];
        if (leftSide) sides.reverse();
        return sides.flatMap((x) => [[x, py - 20], [x, py + 5]]);
      });
      if (!placed) suppressed++;
    }
    function annotations() {
      const emphasized = (row) =>
        selected === row || (row.id && selected?.owner === row.id) ||
        (net && list(row.o.pins).some((p) => str(p?.net) === net));
      for (const hot of [true, false]) {
        if (pinLabels && (hot || scale >= base * 2)) {
          for (const pin of view.pins) {
            const on = net ? str(pin.p.net) === net : pin.row === selected;
            if (on === hot) pinCaption(pin, hot);
          }
        }
        if (mode === 'schematic') {
          for (const row of view.devices)
            if (row.box && !!emphasized(row) === hot) deviceCaption(row, hot);
        }
      }
    }
    function trace(row, hot) {
      const { o, kind, box } = row;
      const [a, b, w, h] = frame(box);
      if (kind !== 'label' && (a > width + 8 || b > height + 8 || a + w < -8 || b + h < -8)) return;
      const ink = hot ? colors.accent : colors[row.layer?.color] || colors.frame;
      ctx.strokeStyle = ctx.fillStyle = ink;
      ctx.lineWidth = hot ? 2 : 1;
      ctx.globalAlpha = hot ? 1 : selected || net ? 0.55 : 0.94;
      if (kind === 'instance') {
        if (!row.outline && !hot) return;
        ctx.setLineDash([5, 4]);
        ctx.strokeRect(a, b, w, h);
        ctx.setLineDash([]);
        if (mode !== 'schematic' && w > 40 && h > 19) {
          ctx.font = '11px Consolas, monospace';
          ctx.textAlign = 'left';
          ctx.fillText(str(o.name || o.master || row.id), a + 4, b + 14, Math.max(20, w - 8));
        }
        return;
      }
      if (kind === 'label') {
        ctx.textAlign = 'left';
        ctx.font = (hot ? 'bold ' : '') + typeface;
        const px = x(o.at[0]),
          py = y(o.at[1]);
        if (py < -2 || py > height + 13 || px > width) return;
        // Preserve the native label anchor. At fit scale, defer colliding text to
        // the object inspector instead of moving its anchor to a different net.
        const shorten = simplifyLabels || hot;
        const max = Math.min(width - px - 4, shorten ? Math.min(170, Math.max(30, x(view.bbox[2]) - px)) : Infinity);
        const line = fitText(o.text, max, shorten ? 28 : Infinity);
        if (line !== o.text) suppressed++;
        if (!line) return;
        const metrics = ctx.measureText(line), span = metrics.width;
        if (px + span < 0) return;
        if (!reserve(px, py - 12, span, 14)) {
          if (line === o.text) suppressed++;
          return;
        }
        ctx.fillText(line, px, py);
        // An ellipsis alone may only paint two pixels high. Keep it clickable up to the x-height.
        const ascent = Math.max(7, metrics.actualBoundingBoxAscent ?? 12);
        const descent = Math.max(0, metrics.actualBoundingBoxDescent ?? 2);
        labelRects.set(row, { left: px, right: px + span, top: py - ascent, bottom: py + descent });
        return;
      }
      ctx.beginPath();
      if (kind === 'ellipse') ctx.ellipse(a + w / 2, b + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
      else if (kind === 'rect') ctx.rect(a, b, w, h);
      else {
        ctx.moveTo(x(o.points[0][0]), y(o.points[0][1]));
        for (let i = 1; i < o.points.length; i++) ctx.lineTo(x(o.points[i][0]), y(o.points[i][1]));
        if (kind === 'polygon') ctx.closePath();
        else if (Number.isFinite(o.width) && o.width > 0) ctx.lineWidth = Math.max(1, o.width * scale);
      }
      if (['rect', 'polygon', 'ellipse'].includes(kind)) {
        const alpha = ctx.globalAlpha;
        ctx.globalAlpha = alpha * (hot ? 0.34 : 0.19);
        ctx.fill();
        ctx.globalAlpha = alpha;
      }
      ctx.stroke();
    }
    function paint() {
      if (disposed || !width || logical(mode)) return;
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      ctx.globalAlpha = 1;
      ctx.fillStyle = colors.canvas;
      ctx.fillRect(0, 0, width, height);
      labelRects.clear();
      zoom.textContent = Math.round((scale / base) * 100) + '%';
      if (!view?.bbox) {
        ctx.font = '14px sans-serif';
        ctx.textAlign = 'center';
        ctx.fillStyle = colors.ink;
        ctx.fillText('缺少有效的原生边界，无法绘图', width / 2, height / 2);
        return;
      }
      if (grid) {
        const step = 10 ** Math.ceil(Math.log10(14 / scale)) * scale;
        ctx.fillStyle = colors.grid;
        if (Number.isFinite(step) && step > 1) {
          for (let i = ((x(0) % step) + step) % step; i < width; i += step)
            for (let j = ((y(0) % step) + step) % step; j < height; j += step) ctx.fillRect(i, j, 1.4, 1.4);
        }
      }
      ctx.lineCap = 'butt';
      ctx.lineJoin = 'miter';
      labelsTaken.clear();
      suppressed = 0;
      // Reserve selected text first, so colliding labels are neither painted over nor selectable.
      const labels = [], highlighted = [], hotShapes = [];
      // Cull in native coordinates before projecting paths. Text uses a screen
      // font, so its native anchor alone cannot tell us whether it is visible.
      const [left, top] = world(-8, -8), [right, bottom] = world(width + 8, height + 8);
      const minShape = 0.75 / scale;
      for (const row of view.rows) {
        if (!visible(row)) continue;
        if (row.kind === 'label') {
          if (row !== selected) (chosen(row) ? highlighted : labels).push(row);
          continue;
        }
        const box = row.box;
        if (pmic && (box[0] > right || box[2] < left || box[1] > top || box[3] < bottom)) continue;
        if (chosen(row)) hotShapes.push(row);
        else if (!pmic || row === selected || Math.max(box[2] - box[0], box[3] - box[1]) >= minShape)
          trace(row, false);
      }
      for (const row of hotShapes) trace(row, true);
      if (selected?.kind === 'label' && visible(selected)) trace(selected, true);
      for (const row of highlighted) trace(row, true);
      for (const row of labels) trace(row, false);
      ctx.globalAlpha = 1;
      if (frames) annotations();
      labelStatus.textContent = suppressed ? '简化 ' + suppressed + ' 条标注 · 可放大或查看参数' : '';
      if (frames)
        for (const { p, row } of view.pins) {
          if (pmic && (p.x < left || p.x > right || p.y < bottom || p.y > top)) continue;
          const hot = net ? str(p.net) === net : row === selected;
          ctx.fillStyle = hot ? colors.accent : colors.pin;
          const a = x(p.x),
            b = y(p.y),
            size = hot ? 5 : 3;
          ctx.fillRect(a - size / 2, b - size / 2, size, size);
        }
      const box = view.bbox,
        [a, b, w, h] = frame(box);
      ctx.strokeStyle = colors.border;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 4]);
      ctx.strokeRect(a, b, w, h);
      ctx.setLineDash([]);
      ctx.fillStyle = colors.faint;
      ctx.strokeStyle = colors.axis;
      ctx.font = '11px Consolas,monospace';
      ctx.textAlign = 'center';
      if (a >= 1 && a + w < width && b > 27 && w > 0) {
        const j = b - 16;
        ctx.beginPath();
        ctx.moveTo(a, j - 4);
        ctx.lineTo(a, j + 4);
        ctx.moveTo(a, j);
        ctx.lineTo(a + w, j);
        ctx.moveTo(a + w, j - 4);
        ctx.lineTo(a + w, j + 4);
        ctx.stroke();
        ctx.fillText(fmt(box[2] - box[0]) + ' ' + unit, a + w / 2, j - 6);
      }
      if (b >= 0 && b + h < height && a > 29 && h > 0) {
        ctx.save();
        ctx.translate(a - 16, b + h / 2);
        ctx.rotate(-Math.PI / 2);
        ctx.beginPath();
        ctx.moveTo(-h / 2, -4);
        ctx.lineTo(-h / 2, 4);
        ctx.moveTo(-h / 2, 0);
        ctx.lineTo(h / 2, 0);
        ctx.moveTo(h / 2, -4);
        ctx.lineTo(h / 2, 4);
        ctx.stroke();
        ctx.fillText(fmt(box[3] - box[1]) + ' ' + unit, 0, -6);
        ctx.restore();
      }
      if (!view.rows.length) {
        ctx.fillStyle = colors.faint;
        ctx.font = '14px sans-serif';
        ctx.fillText('仅有边界，未提供可绘图元', width / 2, height / 2);
      }
      ruler();
    }

    function nameOf(row) {
      return str(row.o.name || row.o.text || row.o.net || row.id || names[row.kind]);
    }
    function focusBox(b, row) {
      if (!b) return;
      // In a comparison a moved object must be visible on both sides, including after re-location.
      if (row) for (const peer of peers) {
        const other = peer.selection();
        if (!other?.box || (row.id || row.o.name) !== (other.id || other.o.name)) continue;
        const box = other.box;
        b = [Math.min(b[0], box[0]), Math.min(b[1], box[1]), Math.max(b[2], box[2]), Math.max(b[3], box[3])];
      }
      tracked = b;
      // A moved pair can span more than either drawing. Fit the union in both panes.
      let boxScale = fitScale(b);
      for (const peer of peers) boxScale = Math.min(boxScale, peer.fitScale(b));
      const minScale = Math.min(base, boxScale);
      scale = b[2] === b[0] && b[3] === b[1] ? base * 3 :
        Math.max(minScale, Math.min(base * 128, boxScale * (compact ? 0.84 : 0.68)));
      cx = b[0] + (b[2] - b[0]) / 2;
      cy = b[1] + (b[3] - b[1]) / 2;
      moved();
    }
    function emitSelection(pin, parameter) {
      if (typeof options.onSelect !== 'function') return;
      options.onSelect(selected?.o || null, {
        mode,
        net,
        kind: selected?.kind,
        ...(selected?.owner && selected.id ? { objectId: selected.id } : {}),
        ...(pin ? { pin: str(pin.name) } : {}),
        ...(parameter ? { parameter } : {}),
      });
    }
    function pick(row, emit = false, locate = false, signal = '', pin = null, parameter = '') {
      if (!locate) tracked = null;
      // A positioned pin takes hit-test priority over the shapes underneath.
      // Keep its own shape's identity when both describe the same contact.
      if (pin && !parameter && row?.kind === 'instance' && row.id && !logical(mode) && point([pin.x, pin.y])) {
        const shape = view.byId.get(childId(row.id, str(pin.id) || str(pin.name)));
        if (shape?.owner === row.id && visible(shape) && contains(shape, pin.x, pin.y, 0) &&
            (!shape.o.net || !pin.net || shape.o.net === pin.net)) row = shape;
      }
      selected = row || null;
      net = netName(signal || row?.o.net);
      activePin = pin;
      if (row) {
        if (row.layer) row.layer.show = true;
        else frames = true;
        tab = 'info';
        if (locate && !logical(mode)) focusBox(row.box, row);
      }
      sidebar();
      if (mode === 'topology') topology?.sync(locate);
      if (mode === 'pinmap') mapController?.sync(locate);
      repaint();
      if (emit) emitSelection(pin, parameter);
    }
    function select(id) {
      if (disposed) return false;
      if (id == null) {
        pick(null);
        return true;
      }
      for (const code of [mode, ...available.filter((k) => k !== mode)]) {
        const target = views.get(code), key = str(id);
        let row = target?.lookup(key);
        if (!row && key && (compact || options.focusId != null)) {
          const named = target?.rows.filter((r) => str(r.o.name) === key);
          if (named?.length === 1) row = named[0];
        }
        if (row) {
          if (logical(code) && row.kind !== 'instance') continue;
          if (code !== mode) change(code);
          pick(row, false, true);
          return true;
        }
      }
      return false;
    }
    function objectList() {
      const input = el('input', 'search');
      input.type = 'search';
      input.placeholder = '对象、网络、实例或引脚名';
      input.setAttribute('aria-label', '搜索对象、网络或引脚');
      input.value = query;
      const items = el('div', 'items'), results = el('div', 'results');
      const { terminals } = view;
      if (terminals.length) {
        const terms = el('details', 'terms');
        terms.append(el('summary', 'subtitle', '端口 · ' + terminals.length));
        terms.ontoggle = () => {
          if (!terms.open || !terms.isConnected) return;
          terms.ontoggle = null;
          const fragment = document.createDocumentFragment();
          for (const t of terminals) {
            const b = button(
              [t.name, t.dir, t.net, Number.isFinite(t.pins) ? t.pins + ' 针' : ''].filter(Boolean).join(' · '),
              'net',
            );
            b.dataset.dvNet = netName(t.net);
            b.disabled = !b.dataset.dvNet;
            fragment.append(b);
          }
          terms.append(fragment);
        };
        items.append(terms);
      }
      items.append(results);
      const ordered = logical(mode) ? view.devices : view.searchRows;
      function populate() {
        const q = searchText(query).trim();
        const rows = q ? ordered.filter((r) => r.searchKey.includes(q)) : ordered;
        const content = document.createDocumentFragment();
        content.append(el('small', 'dim', rows.length + ' 个对象 · 选择后定位'));
        for (const row of rows.slice(0, limit)) {
          const b = button('', 'locate');
          b.dataset.dvKey = row.key;
          b.title = [nameOf(row), row.id].join(' · ');
          b.append(
            el('b', 'name', nameOf(row)),
            el(
              'small',
              'dim',
              [names[row.kind], row.o.master || row.o.layer, visible(row) ? '' : '已隐藏']
                .filter(Boolean)
                .join(' · '),
            ),
          );
          content.append(b);
        }
        if (rows.length > limit) content.append(button('再看 60 项', 'more'));
        results.replaceChildren(content);
      }
      input.oninput = () => {
        query = input.value;
        limit = 60;
        populate();
      };
      panel.append(input, items);
      populate();
    }
    function layerList() {
      const all = el('div', 'tools');
      all.append(button('全显', 'all'), button('清空', 'none'));
      panel.append(all);
      function toggle(title, checked, change, tone, index) {
        const label = el('label', 'layer'),
          check = el('input', 'toggle');
        check.type = 'checkbox';
        check.checked = checked;
        if (index != null) check.dataset.dvLayer = index;
        check.onchange = () => {
          change(check.checked);
          repaint();
        };
        label.append(check);
        if (tone) {
          const chip = el('i', 'chip');
          chip.style.backgroundColor = swatch(tone);
          label.append(chip);
        }
        label.append(el('span', 'caption', title));
        panel.append(label);
      }
      toggle('坐标网格', grid, (v) => (grid = v));
      toggle('简化重叠和过长标注', simplifyLabels, (v) => (simplifyLabels = v));
      toggle('实例框与引脚标记', frames, (v) => (frames = v), 'frame');
      if (mode === 'schematic')
        toggle('主单元与关键参数', deviceLabels, (v) => (deviceLabels = v), 'mint');
      if (view.pins.length)
        toggle('引脚名与网名', pinLabels, (v) => (pinLabels = v), 'pin');
      view.layers.forEach((layer, i) =>
        toggle(
          ['层 ' + layer.name, '用途 ' + layer.purpose, layer.count + ' 项'].join(' · '),
          layer.show,
          (v) => (layer.show = v),
          layer.color,
          i,
        ),
      );
    }

    // This diagram groups only explicit instance-pin net names. It does not
    // create coordinates, claim physical connectivity, or infer device types.
    function buildPinMap() {
      const sch = views.get('schematic');
      const rows = sch.devices.filter((r) => list(r.o.pins).some(Boolean));
      const head = el('div', 'wireHead'),
        body = el('div', 'wireBody');
      const cols = [rows[0], rows[1]];
      const heading = el('div', 'wireIntro');
      heading.append(
        el('b', '', '器件连线 · 按网名重排'),
        el('span', 'dim', '只查逻辑关系，位置不对应原图。点击引脚或网名查看详情。'),
      );
      const caption = el('div', 'wireNotes');
      pinmap.append(heading, head, body, caption);
      let links = [];
      let tip = '';
      function setDevice(i, r) {
        if (r === cols[1 - i]) cols[1 - i] = cols[i];
        cols[i] = r;
        tab = 'info';
        pick(r, true);
        draw();
      }
      function device(i) {
        const box = el('div', 'wireDevice'),
          r = cols[i];
        if (!r) {
          box.append(el('b', '', '端口记录'));
          return box;
        }
        const title = captionButton(nameOf(r), 'locate');
        title.dataset.dvKey = r.key;
        const master = el('span', 'wireMaster', r.o.master);
        const line = el('div', 'wireLabel');
        line.append(title, master);
        box.append(line);
        if (rows.length > 2) {
          const sel = el('select', 'wireChoose');
          sel.setAttribute('aria-label', i ? '右侧实例' : '左侧实例');
          for (const entry of rows) {
            const opt = el('option', '', nameOf(entry));
            opt.value = String(entry.key);
            opt.selected = entry === r;
            sel.append(opt);
          }
          sel.onchange = () => setDevice(i, sch.rows[Number(sel.value)]);
          box.append(sel);
        }
        const keys = r.keyParams;
        const ps = el('div', 'wireSpecs');
        for (const [key, value] of keys.slice(0, 6)) {
          if (!str(value)) continue;
          const b = button(key + ' ' + str(value), 'wireParam');
          b.title = key + ' ' + str(value);
          b.onclick = () => pick(r, true, false, '', null, key);
          ps.append(b);
        }
        if (!ps.childElementCount) ps.append(el('small', 'dim', '参数见对象详情'));
        box.append(ps);
        return box;
      }
      function draw(locate = false) {
        const nets = new Map();
        const noName = [];
        function line(signal) {
          if (!nets.has(signal)) nets.set(signal, [[], []]);
          return nets.get(signal);
        }
        const terms = new Map();
        for (const t of sch.terminals) {
          const signal = netName(t.net);
          if (!signal) continue;
          line(signal);
          if (!terms.has(signal)) terms.set(signal, []);
          terms.get(signal).push(t);
        }
        for (const [i, r] of cols.entries())
          if (r)
            list(r.o.pins).forEach((p, j) => {
              if (!p) return;
              const signal = netName(p.net);
              if (!signal) {
                noName.push(nameOf(r) + ' · ' + (str(p.name) || String(j + 1)));
                return;
              }
              line(signal)[i].push({ p, j });
            });
        const visible = [...nets].filter(([, groups]) => groups.some((g) => g.length));
        const summary = el('div', 'wireCount');
        summary.append(el('b', '', visible.length + ' 网'), el('span', 'dim', '所选器件'));
        head.replaceChildren(device(0), summary, device(1));
        body.replaceChildren();
        links = [];
        for (const [index, [signal, groups]] of visible.entries()) {
          const ln = el('div', 'wireRow');
          ln.style.setProperty('--signal', swatch(palette[index % palette.length]));
          const chip = captionButton(signal, 'net');
          chip.classList.add('dv-wireNet');
          chip.dataset.dvNet = signal;
          chip.dataset.dvNetwork = signal;
          const termsHere = terms.get(signal) || [];
          if (termsHere.length) chip.title += '\n端口 ' + termsHere.map((t) => str(t.name)).join(' / ');
          const sides = groups.map((ends, i) => {
            const side = el('div', 'wireSide');
            const r = cols[i];
            if (!r && termsHere.length) {
              side.append(el('b', 'wirePort', termsHere.map((t) => str(t.name)).join(' / ')));
            } else {
              for (const { p, j } of ends) {
                const b = button(str(p.name) || '引脚 ' + (j + 1), 'netPin');
                b.dataset.dvKey = r.key;
                b.dataset.dvPin = j;
                b.title = nameOf(r) + ' · ' + str(p.name) + ' → ' + signal;
                side.append(b);
              }
            }
            if (!side.childElementCount) {
              side.append(el('span', 'dim', '—'));
              side.classList.add('dv-blank');
            }
            return side;
          });
          const center = el('div', 'wireHub');
          center.append(chip);
          ln.append(sides[0], center, sides[1]);
          body.append(ln);
          links.push({ signal, ln, chip });
        }
        const missing = sch.devices.length - rows.length;
        tip = '列出所选实例的同名网络。';
        if (missing) tip += '另有 ' + missing + ' 个实例没有显式引脚记录，可在连接表核查。';
        if (noName.length) tip += '未连线显示的空网名引脚 ' + noName.length + ' 个。';
        if (!visible.length) tip = '未提供可匹配的网名，未作推测。' + tip;
        caption.textContent = tip;
        sync(locate);
      }
      function sync(locate = false) {
        if (locate) {
          const target = selected || (net && !links.some((link) => link.signal === net) &&
            rows.find((r) => r.o.pins.some((p) => netName(p?.net) === net)));
          if (target && rows.includes(target) && !cols.includes(target)) {
            cols[0] = target;
            return draw(true);
          }
        }
        for (const { signal, ln, chip } of links) {
          chip.setAttribute('aria-pressed', String(net === signal));
          ln.dataset.hot = net ? (net === signal ? 'yes' : 'no') : '';
          for (const pin of ln.querySelectorAll('[data-dv-pin]')) {
            const row = sch.rows[Number(pin.dataset.dvKey)];
            const active = row === selected && row.o.pins[Number(pin.dataset.dvPin)] === activePin;
            pin.setAttribute('aria-pressed', String(active));
          }
        }
        if (locate) {
          const target = body.querySelector('[data-dv-pin][aria-pressed=true]') ||
            body.querySelector('.dv-wireNet[aria-pressed=true]') ||
            (selected && head.querySelector('[data-dv-key="' + selected.key + '"]'));
          reveal(pinmap, target);
        }
      }
      draw();
      return {
        sync,
        reset: () => {
          pinmap.scrollTop = 0;
        },
      };
    }

    function buildTopology() {
      const schematic = views.get('schematic'),
        names = [],
        known = new Set(),
        entries = [],
        withoutPins = [];
      function include(n) {
        const k = netName(n);
        if (k && !known.has(k)) {
          known.add(k);
          names.push(k);
        }
      }
      const positioned = schematic.pins.length;
      for (const t of schematic.terminals) include(t.net);
      // Only explicit net names establish membership. A coincident terminal or
      // a text label alone cannot supply the missing connection for a device.
      for (const row of schematic.devices) {
        const pins = list(row.o.pins).filter(Boolean);
        if (!pins.length) withoutPins.push({ row, name: '无引脚记录', signal: '' });
        for (const p of pins) {
          include(p.net);
          entries.push({ row, p, name: str(p.name) || '未命名引脚', signal: netName(p.net) });
        }
      }
      for (const t of schematic.terminals)
        entries.push({ terminal: t, name: str(t.dir) || '未标方向', signal: netName(t.net) });
      for (const entry of withoutPins) entries.push(entry);
      for (const r of schematic.rows) if (r.kind !== 'instance') include(r.o.net);

      const intro = el('div', 'topIntro'),
        text = el('div', 'topLead');
      text.append(
        el('b', 'topTitle', '按网名整理，非原生坐标'),
        el(
          'span',
          'dim',
          schematic.devices.length +
            ' 个实例 · ' +
            schematic.allPins.length +
            ' 个引脚 · ' +
            schematic.terminals.length +
            ' 个端口 · ' +
            names.length +
            ' 个网络',
        ),
      );
      const clear = button('清除选择', 'clearTopology');
      clear.onclick = () => pick(null, true);
      intro.append(text, clear);
      const legend = el('div', 'topLegend');
      legend.append(
        el('span', 'netLegend', '●　明确记录的连接'),
        el('span', 'dim', '空白格不推断连接。' + (withoutPins.length ? withoutPins.length + ' 个无引脚记录实例列于末尾。' : '')),
      );
      if (positioned < schematic.allPins.length)
        legend.append(el('span', 'absent', schematic.allPins.length - positioned + ' 个引脚缺少原生坐标'));
      const wrap = el('div', 'matrixWrap'),
        pager = el('div', 'pager');
      wrap.tabIndex = 0;
      wrap.setAttribute('aria-label', '连接矩阵，按引脚行和网络列查看。');
      const table = el('table', 'matrix'), thead = el('thead');
      table.setAttribute('aria-label', '器件引脚和显式网络连接');
      wrap.append(table);
      topo.append(intro, legend, wrap, pager);
      function syncHeader() {
        const height = Math.ceil(thead.getBoundingClientRect().height);
        if (height) wrap.style.scrollPaddingTop = height + 'px';
        return height;
      }
      const headerObserver = new ResizeObserver(syncHeader);
      headerObserver.observe(thead);
      events.signal.addEventListener('abort', () => headerObserver.disconnect());
      const rowSize = 100,
        colSize = 16;
      let rowStart = 0,
        colStart = 0,
        activeEntry = null,
        marks = [];
      function activate(item) {
        activeEntry = item;
        tab = 'info';
        if (item.row) pick(item.row, true, false, item.signal, item.p || null);
        else {
          pick(null, false, false, item.signal);
          if (typeof options.onSelect === 'function')
            options.onSelect(item.terminal, { mode, kind: 'terminal', net });
        }
      }
      function track(node, entry, signal) {
        marks.push({ node, entry, signal });
      }
      function highlight() {
        for (const mark of marks) {
          const { node, entry, signal } = mark;
          const column = !!net && signal === net;
          const device = !!selected && entry?.row === selected;
          const specific =
            !!entry &&
            (activePin
              ? device && entry.p === activePin
              : entry === activeEntry && ((entry.row && device) || (!entry.row && net === entry.signal)));
          node.classList.toggle('dv-netOn', column);
          node.classList.toggle('dv-deviceOn', device);
          node.classList.toggle('dv-pinOn', specific);
          if (node.tagName === 'BUTTON') node.setAttribute('aria-pressed', String(specific || column || device));
        }
      }
      function nav(title, start, size, total, move) {
        if (total <= size) return;
        const group = el('div', 'tools'),
          prev = button('上一页', 'page'),
          next = button('下一页', 'page');
        prev.disabled = !start;
        next.disabled = start + size >= total;
        prev.onclick = () => move(start - size);
        next.onclick = () => move(start + size);
        group.append(
          el('small', 'dim', title + ' ' + (start + 1) + '–' + Math.min(total, start + size) + ' / ' + total),
          prev,
          next,
        );
        pager.append(group);
      }
      function render() {
        marks = [];
        const nets = names.slice(colStart, colStart + colSize),
          page = entries.slice(rowStart, rowStart + rowSize);
        const top = el('tr'),
          body = el('tbody');
        table.style.minWidth = 206 + nets.length * 54 + 'px';
        top.append(el('th', 'deviceHeader', '实例 / 端口'), el('th', 'pinHeader', '引脚'));
        for (const signal of nets) {
          const th = el('th', 'netHeader'),
            b = captionButton(signal, 'column');
          b.dataset.dvNetwork = signal;
          b.onclick = () => {
            activeEntry = null;
            tab = 'info';
            pick(null, true, false, net === signal ? '' : signal);
          };
          track(th, null, signal);
          track(b, null, signal);
          th.append(b);
          top.append(th);
        }
        thead.replaceChildren(top);
        for (let i = 0; i < page.length; i++) {
          const entry = page[i],
            { row, p, signal, terminal } = entry;
          const tr = el('tr', terminal ? 'terminalRow' : 'deviceRow');
          track(tr, entry, '');
          if (!row || i === 0 || page[i - 1].row !== row) {
            const device = el('th', 'deviceCell');
            let n = 1;
            if (row) while (page[i + n]?.row === row) n++;
            device.rowSpan = n;
            device.scope = 'rowgroup';
            const title = row ? nameOf(row) : str(terminal.name) || '未命名端口';
            const open = button('', 'entry');
            const name = el('b', 'matrixName', title);
            name.title = title;
            open.append(name, el('small', 'dim', row ? row.o.master || '实例' : '端口'));
            if (row) {
              const main = row.keyParams;
              if (main.length) {
                const params = el('small', 'miniParams', main.map(([k, v]) => k + '=' + str(v)).join('　'));
                params.title = params.textContent;
                open.append(params);
              }
              open.dataset.dvDevice = row.id;
              open.onclick = () => {
                activeEntry = null;
                pick(row, true);
              };
            } else open.onclick = () => activate(entry);
            device.append(open);
            track(device, entry, '');
            tr.append(device);
          }
          const pin = el('th', 'pinCell'),
            key = button(entry.name, 'entry');
          pin.scope = 'row';
          if (row && !p) key.classList.add('dv-noPins');
          key.onclick = () => activate(entry);
          if (p) key.title = point([p.x, p.y]) ? fmt(p.x) + ', ' + fmt(p.y) + ' ' + unit : '无原生坐标';
          pin.append(key);
          tr.append(pin);
          const hasSignal = nets.includes(signal);
          if (!hasSignal) {
            const miss = el(
              'td',
              'unmapped',
              signal ? '网名在其他列页 · ' + signal : row && !p ? '未提供引脚，无法推断网络' : '未提供网名',
            );
            miss.colSpan = Math.max(1, nets.length);
            tr.append(miss);
          } else
            for (const col of nets) {
              const td = el('td', 'crossCell');
              track(td, entry, col);
              if (signal === col) {
                const dot = button('●', 'junction');
                dot.dataset.dvNetwork = signal;
                dot.dataset.dvDevice = row?.id || '';
                dot.dataset.dvPort = p ? entry.name : str(terminal.name);
                dot.setAttribute(
                  'aria-label',
                  [row ? nameOf(row) : terminal.name, entry.name, signal].join(' · '),
                );
                dot.title = dot.getAttribute('aria-label');
                dot.onclick = () => activate(entry);
                td.append(dot);
                track(dot, entry, col);
              }
              tr.append(td);
            }
          body.append(tr);
        }
        if (!entries.length) {
          const tr = el('tr'),
            lone = el('td', 'unmapped', '没有可用的实例或端口记录。');
          lone.colSpan = nets.length + 2;
          tr.append(lone);
          body.append(tr);
        }
        table.replaceChildren(thead, body);
        pager.replaceChildren();
        nav('行', rowStart, rowSize, entries.length, (n) => {
          rowStart = n;
          render();
          wrap.scrollTop = 0;
        });
        nav('网络', colStart, colSize, names.length, (n) => {
          colStart = n;
          render();
          wrap.scrollLeft = 0;
        });
        pager.hidden = !pager.childElementCount;
        highlight();
      }
      function sync(locate) {
        if (!selected && !net) activeEntry = null;
        const target = entries.findIndex(
          (e) => selected && e.row === selected && (!activePin || e.p === activePin),
        );
        const column = names.indexOf(net);
        const nr = target < 0 ? rowStart : Math.floor(target / rowSize) * rowSize;
        const nc = column < 0 ? colStart : Math.floor(column / colSize) * colSize;
        if (nr !== rowStart || nc !== colStart) {
          rowStart = nr;
          colStart = nc;
          render();
        } else highlight();
        if (locate) {
          const mark =
            table.querySelector('.dv-pinOn [data-dv-action=junction].dv-netOn') ||
            table.querySelector('.dv-deviceOn [data-dv-action=junction].dv-netOn') ||
            table.querySelector('.dv-deviceOn .dv-deviceCell .dv-btn') ||
            table.querySelector('.dv-netHeader.dv-netOn');
          if (mark) {
            const top = syncHeader(), left = parseFloat(getComputedStyle(wrap).scrollPaddingLeft) || 0;
            reveal(wrap, mark, mark.closest('thead') ? 0 : top, mark.closest('.dv-deviceCell') ? 0 : left);
          }
        }
      }
      render();
      return {
        sync,
        reset() {
          rowStart = colStart = 0;
          activeEntry = null;
          render();
          wrap.scrollTop = wrap.scrollLeft = 0;
        },
      };
    }
    function pinDetails(title, pins, makePin, addShapes, open = false) {
      const hit = el('details', 'terms');
      hit.append(el('summary', 'subtitle', title));
      hit.ontoggle = () => {
        if (!hit.open || !panel.contains(hit)) return;
        hit.ontoggle = null;
        const fragment = document.createDocumentFragment();
        const count = Math.min(pinLimit, pins.length);
        for (let i = 0; i < count; i++) fragment.append(makePin(pins[i]));
        if (count < pins.length) {
          const expand = button('展开全部 ' + pins.length + ' 个引脚', 'expandPins');
          expand.onclick = () => {
            const rest = document.createDocumentFragment();
            for (let i = count; i < pins.length; i++) rest.append(makePin(pins[i]));
            const first = rest.firstElementChild;
            expand.replaceWith(rest);
            first?.focus({ preventScroll: true });
          };
          fragment.append(expand);
        }
        addShapes?.(fragment);
        hit.append(fragment);
      };
      panel.append(hit);
      if (open) {
        // Choosing a small network's column explicitly opens its destinations.
        hit.open = true;
        hit.ontoggle();
      }
    }
    function details() {
      if (net) {
        const match = view.rows.filter((r) => str(r.o.net) === net);
        const pins = view.allPins.filter(({ p }) => str(p.net) === net);
        panel.append(
          el('p', 'netName', '网络 · ' + net),
          el('small', 'dim', match.length + ' 个图元 · ' + pins.length + ' 个引脚'),
        );
        function netPin({ row, p, i }) {
          const target = button(nameOf(row) + ' · ' + str(p.name), 'netPin');
          target.dataset.dvKey = row.key;
          target.dataset.dvPin = i;
          return target;
        }
        function netShapes(fragment) {
          const inNet = match.slice(0, 60);
          for (const r of inNet) {
            const target = button(names[r.kind] + ' · ' + (r.id || nameOf(r)) + ' · ' + str(r.o.layer), 'locate');
            target.dataset.dvKey = r.key;
            fragment.append(target);
          }
          if (match.length > inNet.length) fragment.append(el('small', 'dim', '其余图元请在对象页按网络检索。'));
        }
        if (match.length || pins.length)
          pinDetails('按网络定位', pins, netPin, netShapes, mode === 'topology' && !selected && pins.length <= pinLimit);
        const off = button('取消网络高亮', 'noNet');
        panel.append(off);
      }
      if (!selected) {
        if (!net) panel.append(el('p', 'dim', '点击图上的对象，或从对象列表选择后查看参数。'));
        return;
      }
      const row = selected,
        o = row.o;
      panel.append(el('h3', 'subtitle', nameOf(row)));
      if (activePin)
        panel.append(
          el(
            'div',
            'pinInfo',
            '引脚 ' +
              (str(activePin.name) || '未命名') +
              ' · ' +
              (point([activePin.x, activePin.y])
                ? fmt(activePin.x) + ', ' + fmt(activePin.y) + ' ' + unit
                : '未提供原生坐标'),
          ),
        );
      if (row.box && view.bbox)
        panel.append(button(logical(mode) ? '定位到原理图' : '定位到图中', 'locateSelected'));
      else panel.append(el('p', 'warn', '缺少实例或视图边界，无法原位定位。'));
      const dl = el('dl', 'params');
      panel.append(dl);
      function entry(k, v) {
        if (v == null || v === '') return;
        dl.append(el('dt', 'dim', k), el('dd', 'value', v));
      }
      entry('编号', row.id);
      entry('类型', names[row.kind]);
      entry('名称', o.name);
      entry('主单元', o.master);
      entry('朝向', o.orient);
      entry('图层', o.layer);
      entry('用途', o.purpose);
      entry('网络', o.net);
      entry('标注', o.text);
      if (Number.isFinite(o.width)) entry('线宽', fmt(o.width) + ' ' + unit);
      if (bounds(o.bbox)) entry('边界', o.bbox.map(fmt).join(', ') + ' ' + unit);
      if (point(o.at)) entry('坐标', o.at.map(fmt).join(', ') + ' ' + unit);
      if (row.outline) panel.append(el('p', 'warn', '没有展开图元。虚线框只表示实例边界。'));
      if (row.owner && view.byId.has(row.owner)) {
        const owner = button('定位所属实例 · ' + row.owner, 'locate');
        owner.dataset.dvKey = view.byId.get(row.owner).key;
        panel.append(owner);
      }
      if (row.parameters?.length || (o.params && typeof o.params === 'object')) {
        const params = row.parameters || sortedParams(o);
        if (params.length) {
          const box = el('div', 'attributes');
          box.append(el('strong', 'subtitle', '实例参数'));
          for (const [k, v] of params) {
            const b = button('', 'locateSelected');
            b.dataset.dvParameter = k;
            b.title = '定位此实例';
            b.append(el('small', 'dim', k), el('b', 'value', typeof v === 'object' ? JSON.stringify(v) : str(v)));
            box.append(b);
          }
          panel.insertBefore(box, dl);
        }
      }
      if (row.pinEntries?.length) {
        function devicePin({ p, i }) {
          const b = button([str(p.name) || '未命名引脚', str(p.net) || '无网名'].join(' → '), 'pin');
          b.dataset.dvPin = i;
          return b;
        }
        if (row.pinEntries.length > pinLimit)
          pinDetails('引脚和网络 · ' + row.pinEntries.length, row.pinEntries, devicePin);
        else {
          panel.append(el('strong', 'subtitle', '引脚和网络'));
          for (const entry of row.pinEntries) panel.append(devicePin(entry));
        }
      }
    }
    function sidebar() {
      if (selected) root.dataset.selectedId = selected.id || nameOf(selected);
      else delete root.dataset.selectedId;
      if (compact) {
        const label = selected && (str(selected.o.name) || selected.id || nameOf(selected));
        summary.textContent = (label ? label + ' · ' : '') + '对象与图层';
      }
      for (const b of tabs.children) b.setAttribute('aria-pressed', String(b.dataset.dvAction === tab));
      panel.replaceChildren();
      panel.scrollTop = 0;
      if (!view) return;
      if (tab === 'objects') objectList();
      else if (tab === 'layers') layerList();
      else details();
    }
    function change(code) {
      if (pmic && code === mode && view) return;
      const keep =
        mode !== code &&
        ['topology', 'schematic', 'pinmap'].includes(mode) &&
        ['topology', 'schematic', 'pinmap'].includes(code) &&
        selected?.kind === 'instance'
          ? selected
          : null;
      mode = code;
      root.dataset.mode = mode || '';
      view = views.get(code);
      unit = str(data?.[logical(code) ? 'schematic' : code]?.unit) || str(data?.unit) || '图纸单位';
      const table = logical(mode);
      setMeasure(false);
      tools.hidden = canvas.hidden = bar.hidden = table;
      topo.hidden = mode !== 'topology';
      pinmap.hidden = mode !== 'pinmap';
      tabs.querySelector('[data-dv-action="layers"]').hidden = table;
      if (mode === 'topology' && !topology) topology = buildTopology();
      if (mode === 'pinmap' && !mapController) mapController = buildPinMap();
      tab = 'objects';
      query = '';
      limit = 60;
      selected = keep;
      activePin = null;
      if (keep) tab = 'info';
      net = '';
      frames = true;
      previousHit = null;
      for (const b of switches.children) b.setAttribute('aria-pressed', String(b.dataset.dvAction === mode));
      const hints = list(data?.warnings).filter(
        (w) =>
          typeof w === 'string' &&
          !(mode === 'layout' && w.startsWith('原理图 · ')) &&
          !(mode !== 'layout' && w.startsWith('版图 · ')),
      );
      if (!valid) hints.unshift('不支持的几何版本。');
      if (!table && !view?.bbox) hints.unshift('缺少原生边界，未推测画幅。');
      if (view?.invalid) hints.push(view.invalid + ' 个图元缺失或格式不完整，未绘制。');
      if (view?.duplicates) hints.push(view.duplicates + ' 个对象未编号或编号重复，建议从列表定位。');
      if (!table && view?.unexpanded) hints.push(view.unexpanded + ' 个实例未展开，虚线只示边界。');
      if (!table && view?.allPins.length > view?.pins.length)
        hints.push(
          view.allPins.length -
            view.pins.length +
            ' 个引脚缺少坐标，未补画。' +
            (mode === 'schematic' ? '可在连接表核对网名。' : ''),
        );
      warnings.textContent = hints.join('　');
      warnings.hidden = !hints.length;
      const b = view?.bbox;
      extent.textContent = b ? '宽 ' + fmt(b[2] - b[0]) + ' × 高 ' + fmt(b[3] - b[1]) + ' ' + unit : '无有效画幅';
      cursor.textContent = '滚轮或双指缩放 · 拖动平移';
      sidebar();
      fit();
      if (table) (mode === 'pinmap' ? mapController : topology).sync(true);
      return true;
    }
    function contains(row, px, py, tol) {
      const { box: b, o, kind } = row;
      if (px < b[0] - tol || px > b[2] + tol || py < b[1] - tol || py > b[3] + tol) return false;
      if (kind === 'ellipse')
        return (
          ((2 * px - b[0] - b[2]) / (b[2] - b[0] + 2 * tol)) ** 2 +
            ((2 * py - b[1] - b[3]) / (b[3] - b[1] + 2 * tol)) ** 2 <=
          1
        );
      if (!['line', 'path', 'polygon'].includes(kind)) return true;
      const vertices = o.points;
      const radius = tol + (kind !== 'polygon' && Number.isFinite(o.width) && o.width > 0 ? o.width / 2 : 0);
      let inside = false;
      for (let i = kind === 'polygon' ? 0 : 1; i < vertices.length; i++) {
        const [ax, ay] = vertices[i ? i - 1 : vertices.length - 1],
          [bx, by] = vertices[i];
        const dx = bx - ax,
          dy = by - ay;
        const f = Math.min(1, Math.max(0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy || 1)));
        if (Math.hypot(px - ax - f * dx, py - ay - f * dy) <= radius) return true;
        if (kind === 'polygon' && ay > py !== by > py && px < ((bx - ax) * (py - ay)) / (by - ay) + ax)
          inside = !inside;
      }
      return inside;
    }
    function hit(a, b) {
      if (!view?.bbox) return;
      const [px, py] = world(a, b),
        tol = 4 / scale;
      if (frames)
        for (const { row, p } of view.pins) {
          if (Math.hypot(px - p.x, py - p.y) <= tol) return pick(row, true, false, str(p.net), p);
        }
      const candidates = view.rows.filter((r) => {
        if (!visible(r)) return false;
        if (r.kind !== 'label') return contains(r, px, py, tol);
        const rect = labelRects.get(r);
        return rect && a >= rect.left && a <= rect.right && b >= rect.top && b <= rect.bottom;
      }).reverse();
      const area = (r) => (r.box[2] - r.box[0]) * (r.box[3] - r.box[1]);
      candidates.sort((a, b) => area(a) - area(b));
      const repeated = previousHit && Math.hypot(previousHit.a - a, previousHit.b - b) < 3;
      const pos = repeated ? (candidates.indexOf(selected) + 1) % candidates.length : 0;
      previousHit = { a, b };
      pick(candidates[pos], true);
    }
    on(root, 'click', (event) => {
      const b = event.target.closest('[data-dv-action]');
      if (!b || !root.contains(b)) return;
      const op = b.dataset.dvAction;
      if (views.has(op)) {
        if (change(op)) emitSelection();
        return;
      }
      if (op === 'in' || op === 'out') {
        magnify(op === 'in' ? 1.45 : 1 / 1.45);
        return;
      }
      if (op === 'fit') {
        fit();
        return;
      }
      if (op === 'toggleAside') {
        aside.hidden = !aside.hidden;
        asideBtn.textContent = aside.hidden ? '对象栏' : '收起对象栏';
        asideBtn.setAttribute('aria-expanded', String(!aside.hidden));
        preserveResize();
        return;
      }
      if (op === 'measure') {
        setMeasure(!measuring);
        canvas.focus({ preventScroll: true });
        return;
      }
      if (op === 'snap') {
        snapping = !snapping;
        snapBtn.setAttribute('aria-pressed', String(snapping));
        if (!endPoint) {
          previewPoint = null;
          snapStatus.textContent = startPoint ? '起点 ' + startKind : '自由';
          values.replaceChildren();
          hint.textContent = startPoint ? '点击终点 · Esc 清除' : '点击起点与终点 · Esc 退出';
          repaint();
        }
        return;
      }
      if (op === 'copyMeasure') {
        copyMeasurement();
        return;
      }
      if (!view) return;
      if (['info', 'objects', 'layers'].includes(op)) {
        tab = op;
        sidebar();
        return;
      }
      if (op === 'more') {
        const scroll = panel.scrollTop;
        limit += 60;
        sidebar();
        panel.scrollTop = scroll;
        return;
      }
      if (op === 'all' || op === 'none') {
        view.layers.forEach((l) => (l.show = op === 'all'));
        frames = op === 'all';
        if (op === 'all') deviceLabels = pinLabels = true;
        sidebar();
        repaint();
      }
      if (op === 'locate') {
        const target = view.rows[+b.dataset.dvKey];
        if (logical(mode) && target.kind !== 'instance') change('schematic');
        pick(target, true, true);
      }
      if (op === 'locateSelected' && selected) {
        const row = selected,
          signal = net,
          pin = activePin;
        if (logical(mode)) change('schematic');
        pick(row, true, true, signal, pin, b.dataset.dvParameter);
      }
      if (op === 'netPin' || (op === 'pin' && selected)) {
        const row = op === 'pin' ? selected : view.rows[+b.dataset.dvKey];
        const p = row.o.pins[+b.dataset.dvPin];
        if (point([p.x, p.y])) {
          cx = p.x;
          cy = p.y;
        }
        pick(row, true, logical(mode), str(p.net), p);
        if (!logical(mode) && point([p.x, p.y])) focusBox([p.x, p.y, p.x, p.y]);
      }
      if (op === 'net') {
        tab = 'info';
        pick(null, true, false, b.dataset.dvNet);
      }
      if (op === 'noNet') {
        net = '';
        activePin = null;
        if (logical(mode)) (mode === 'pinmap' ? mapController : topology).sync(false);
        sidebar();
        repaint();
        emitSelection();
      }
    });
    on(
      canvas,
      'wheel',
      (e) => {
        e.preventDefault();
        // Trackpad pinches arrive as Ctrl+wheel with fine pixel deltas.
        const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? height : 1;
        const delta = e.deltaY * unit * (e.ctrlKey ? 0.008 : 0.003);
        magnify(Math.exp(-Math.max(-0.9, Math.min(0.9, delta))), ...xy(e));
      },
      { passive: false },
    );
    const touches = new Map();
    function pinch() {
      const [[ax, ay], [bx, by]] = touches.values();
      return { x: (ax + bx) / 2, y: (ay + by) / 2, distance: Math.hypot(bx - ax, by - ay) };
    }
    on(canvas, 'pointerdown', (e) => {
      const touch = e.pointerType === 'touch';
      if ((drag && (!touch || !touches.size)) || touches.size === 2 || e.button > 1) return;
      const [a, b] = xy(e);
      canvas.setPointerCapture(e.pointerId);
      if (touch) touches.set(e.pointerId, [a, b]);
      drag = touches.size === 2 ? null : { id: e.pointerId, a, b, cx, cy, moved: e.button === 1 };
      canvas.focus({ preventScroll: true });
    });
    on(canvas, 'pointermove', (e) => {
      const [a, b] = xy(e);
      if (touches.has(e.pointerId)) {
        const previous = touches.size === 2 && pinch();
        touches.set(e.pointerId, [a, b]);
        if (previous) {
          const next = pinch();
          if (previous.distance && next.distance)
            magnify(next.distance / previous.distance, previous.x, previous.y, next.x, next.y);
          return;
        }
      }
      if (drag && drag.id === e.pointerId) {
        if (Math.hypot(a - drag.a, b - drag.b) > 3) drag.moved = true;
        if (drag.moved) {
          tracked = null;
          cx = drag.cx - (a - drag.a) / scale;
          cy = drag.cy + (b - drag.b) / scale;
          moved();
        }
      }
      let [px, py] = world(a, b);
      if (measuring && !endPoint && !drag?.moved && (startPoint || snapping)) {
        const { at, kind } = rulerTarget([px, py]);
        [px, py] = at;
        snapStatus.textContent = (startPoint ? '终点 ' : '起点 ') + kind;
        const previous = previewPoint;
        previewPoint = startPoint || kind !== '自由' ? at : null;
        if (previewPoint || previous) repaint();
      }
      cursor.textContent = 'X ' + fmt(px) + '　Y ' + fmt(py) + ' ' + unit;
    });
    function endTouch(e) {
      if (touches.delete(e.pointerId) && touches.size) {
        const [id, [a, b]] = touches.entries().next().value;
        drag = { id, a, b, cx, cy, moved: true };
      }
    }
    on(canvas, 'pointerup', (e) => {
      endTouch(e);
      if (drag?.id !== e.pointerId) return;
      const moved = drag.moved;
      drag = null;
      if (!moved) {
        if (measuring) measurePoint(...xy(e));
        else hit(...xy(e));
      }
    });
    function releasePointers() {
      const ids = drag ? [drag.id] : [...touches.keys()];
      drag = null;
      touches.clear();
      for (const id of ids) {
        if (canvas.hasPointerCapture(id)) canvas.releasePointerCapture(id);
      }
    }
    function cancelDrag(e) {
      // Normal pointerup also fires lostpointercapture. Only interrupt a live gesture.
      if (e.type !== 'blur' && drag?.id !== e.pointerId && !touches.has(e.pointerId)) return;
      if (measuring && startPoint && !endPoint) setMeasure(true);
      else releasePointers();
    }
    on(canvas, 'lostpointercapture', cancelDrag);
    on(canvas, 'pointercancel', cancelDrag);
    function measureKey(e) {
      const modal = document.querySelector('dialog[open]');
      if (modal && !modal.contains(root)) return;
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.repeat || e.isComposing) return;
      if (e.key.toLowerCase() !== 'm' && !(e.key === 'Escape' && measuring)) return;
      if (measureBtn.disabled || !canvas.getClientRects().length ||
          e.target.closest?.('input,select,textarea,[contenteditable]')) return;
      if (!root.contains(e.target) && (e.target !== document.body || document.querySelectorAll('.dv-root').length !== 1))
        return;
      e.preventDefault();
      e.stopPropagation();
      // setMeasure resets both the pending ruler and its readout, even when staying in the mode.
      if (e.key === 'Escape') setMeasure(Boolean(startPoint && !endPoint));
      else setMeasure(!measuring);
      canvas.focus({ preventScroll: true });
    }
    on(canvas, 'keydown', (e) => {
      const k = e.key;
      if (k.startsWith('Arrow')) tracked = null;
      if (k === '+' || k === '=') magnify(1.45);
      else if (k === '-') magnify(1 / 1.45);
      else if (k === 'Home') fit();
      else if (k === 'Escape' && !compact) pick(null, true);
      else if (k === 'ArrowLeft') cx -= 35 / scale;
      else if (k === 'ArrowRight') cx += 35 / scale;
      else if (k === 'ArrowUp') cy += 35 / scale;
      else if (k === 'ArrowDown') cy -= 35 / scale;
      else return;
      e.preventDefault();
      if (k.startsWith('Arrow')) moved();
    });
    function destroy() {
      if (disposed) return;
      disposed = true;
      for (const peer of peers) peer.peers.delete(connection);
      peers.clear();
      releasePointers();
      links.delete(api);
      listeners.clear();
      events.abort();
      observer?.disconnect();
      cancelAnimationFrame(raf);
      root.remove();
      active.delete(container);
    }
    function restoreAnchor(anchor) {
      if (options.focusId != null) {
        select(options.focusId);
        return;
      }
      if (anchor?.mode !== mode || !view) {
        if (options.selectedId != null) select(options.selectedId);
        return;
      }
      if (!compact && !logical(mode) && point([anchor.x, anchor.y]) && point([anchor.x2, anchor.y2]) && anchor.unit === unit) {
        setMeasure(true);
        startPoint = [anchor.x, anchor.y];
        endPoint = [anchor.x2, anchor.y2];
        snapStatus.textContent = '已存坐标';
        updateDistances(endPoint);
        focusBox([Math.min(anchor.x, anchor.x2), Math.min(anchor.y, anchor.y2),
          Math.max(anchor.x, anchor.x2), Math.max(anchor.y, anchor.y2)]);
      } else {
        const row = view.lookup(str(anchor.objectId));
        const owner = row?.owner ? view.byId.get(row.owner) : row;
        const pin = anchor.pin != null && list(owner?.o.pins).find(
          (p) => p?.name === anchor.pin && (!anchor.net || p.net === anchor.net),
        );
        if (row || anchor.net) {
          tab = 'info';
          pick(row, false, true, str(anchor.net || pin?.net), pin || null, anchor.parameter);
        }
        if (pin) reveal(panel, panel.querySelector('.dv-pinInfo'));
        for (const b of panel.querySelectorAll('[data-dv-parameter]')) {
          if (anchor.parameter === b.dataset.dvParameter) {
            b.classList.add('dv-demandParameter');
            reveal(panel, b);
            break;
          }
        }
      }
    }
    const api = Object.freeze({ select, destroy, fit, preserveResize, view: camera, setView, onView });
    try {
      container.replaceChildren(root);
      theme();
      on(window, 'aw-themechange', theme);
      on(window, 'blur', cancelDrag);
      if (!compact) on(document, 'keydown', measureKey, { capture: true });
      if (root.closest('body.cr-offline')) on(matchMedia('(prefers-color-scheme: light)'), 'change', theme);
      setSize();
      change(mode);
      observer = new ResizeObserver(setSize);
      observer.observe(canvas);
      restoreAnchor(options.anchor);
      links.set(api, connection);
      syncWith(options.syncWith);
      active.set(container, api);
      return api;
    } catch (error) {
      destroy();
      throw error;
    }
  }
  window.DesignView = Object.freeze({ mount });
})();
