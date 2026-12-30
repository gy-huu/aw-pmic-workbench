// Knowledge drawer. Everything, including the diagram, is derived from the supplied snapshot.
(() => {
  'use strict';

  const layers = [
    ['experience', '经验', '设计经验与反例'],
    ['standard', '设计规范', '工作规范与原始依据'],
    ['target', '设计指标 / 框架', '设计指标与设计决定'],
    ['parameter', '当前结构参数', '图纸参数与改动'],
  ];
  const groups = [...layers.slice(0, 3), ['pending', '待整理', '随手记与待解问题']];
  const kinds = new Map([
    ['lesson', ['experience', '设计经验']], ['counterexample', ['experience', '反例']],
    ['rule', ['standard', '工作规范']], ['evidence', ['standard', '原始依据']],
    ['target', ['target', '设计指标']], ['decision', ['target', '设计决定']],
    ['note', ['pending', '随手记']], ['question', ['pending', '待解问题']],
  ]);
  const lenses = { current: '当前工作', draft: '待核', stale: '需复查' };
  const libraryNames = { personal: '本人', project: '项目' };
  const states = {
    active: '现行', draft: '待核', stale: '需复查', retired: '已撤回', potential: '潜在',
    running: '执行中', asking: '待拍板', done: '已交付', delivered: '已交付', approved: '已接收',
    queued: '排队中', waiting: '等前置', review: '待判断', blocked: '受阻', stopped: '已停止',
    failed: '未完成', proposed: '候选', candidate: '候选', returned: '已退回', current: '当前基线', sandbox: '本机沙盒稿',
    open: '待接单', accepted: '修改中', clarify: '待补充', declined: '不采纳', verified: '已闭环',
  };
  const pageSize = 200;
  const mounts = new WeakMap();
  let sequence = 0;
  const array = (v) => Array.isArray(v) ? v : [];
  const text = (v) => ['string', 'number', 'boolean'].includes(typeof v) ? String(v) : '';
  const idOf = (v) => text(v?.id ?? v);
  const records = (v) => array(v).filter((item) => item && text(item.id));
  const names = (v) => array(v).map(text).filter(Boolean).join(' · ');
  const shortCode = (id) => id.replace(/^([A-Z]+-)([a-f0-9]{6})[a-f0-9]{20,}$/i, '$1$2');
  const label = (n) => n.type === 'demand' && n.state === 'delivered' ? '待回验'
    : Object.hasOwn(states, n.state) ? states[n.state] : n.state || '未标注';
  const caption = (n) => [n.code, n.title].filter(Boolean).join(' · ');
  const origin = (v, type) => {
    const [kind, id] = text(v.sourceKey).split('|');
    return type === kind ? id || '' : '';
  };
  const jobId = (v) => idOf(v.sourceJob) || origin(v, 'job');
  const reviewId = (v) => idOf(v.reviewId) || origin(v, 'review');
  function drawingPin(value) {
    if (value && typeof value === 'object') return value;
    const [id, rev, sha] = text(value).split('|');
    return { id, rev: rev || undefined, sha };
  }
  const frozen = (step) => [...array(step.coreRefs), ...array(step.coreDynamicRefs)];
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));

  function el(tag, cls, value) {
    const element = document.createElement(tag);
    if (cls) element.className = cls;
    if (value != null) element.textContent = value;
    return element;
  }

  function button(action, title, cls = '', id) {
    const b = el('button', cls, title);
    b.type = 'button';
    if (action) b.dataset.ck = action;
    if (id != null) b.dataset.id = id;
    return b;
  }

  function svg(parent, tag, attrs = {}, value) {
    const child = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [name, val] of Object.entries(attrs)) child.setAttribute(name, val);
    if (value != null) child.textContent = value;
    parent.append(child);
    return child;
  }

  function badge(item) {
    const node = el('span', 'ck-state', label(item));
    node.dataset.state = item.state;
    return node;
  }

  function libraryBadge(item) {
    const node = el('small', 'ck-library-badge', libraryNames[item.library]);
    node.dataset.library = item.library;
    node.title = node.textContent + '知识';
    return node;
  }

  // A walk never changes direction midway. Two items that merely share an ancestor
  // must not light up together. Iteration also tolerates very long and cyclic imports.
  function walk(seeds, links) {
    const seen = new Set(seeds);
    for (const id of seen) {
      const next = links.get(id);
      if (next) for (const key of next.keys()) seen.add(key);
    }
    return seen;
  }

  function chooseRun(runs, requested) {
    const explicit = runs.find((r) => r.id === requested);
    if (explicit) return explicit;
    // The service sends newest first. Keep that order when timestamps are absent or tied.
    let best, bestRank = -1, latest = '';
    for (const run of runs) {
      const active = (state) => run.state === state || array(run.steps).some((s) => s?.state === state);
      const rank = active('asking') ? 2 : active('running') ? 1 : 0;
      const stamp = text(run.created || run.createdAt);
      if (rank > bestRank || (rank === bestRank && stamp > latest)) {
        best = run;
        bestRank = rank;
        latest = stamp;
      }
    }
    return best;
  }

  function comparisonOf(m) {
    const d = m.comparison;
    return d && (!m.baseHash || d.baseSha === m.baseHash) ? d : null;
  }

  function parameterRows(m) {
    const params = m.parameters;
    const rows = Array.isArray(params) ? params
      : params && typeof params === 'object' ? Object.entries(params).map(([name, value]) => ({ name, value })) : [];
    // The verified comparison, where available, supplies the accepted "before" value.
    const byName = new Map();
    for (const row of [...rows, ...array(m.changes), ...array(comparisonOf(m)?.rows)]) {
      const name = text(row?.name ?? row?.label);
      if (name) byName.set(name, { ...byName.get(name), ...row, name });
    }
    return byName.values();
  }

  function indexData(opts) {
    const cards = [], nodes = new Map(), items = new Map(), jobs = new Map();
    const up = new Map(), down = new Map(), incoming = new Map(), outgoing = new Map();
    const current = new Set(), inputs = new Set(), extracted = new Set(), affected = new Set();
    const counts = { draft: 0, stale: 0, retired: 0 };
    const runs = records(opts.runs), materials = records(opts.materials);
    const drawings = new Map([
      ...records(opts.reviewData?.items ?? opts.items),
      ...records(opts.reviewData?.sandboxes ?? opts.sandboxes),
      ...materials,
    ].map((m) => [m.id, m]));
    const run = chooseRun(runs, opts.focusRunId);
    const project = opts.project || {};
    const goalId = idOf(project) || 'goal';
    const put = (node) => {
      nodes.set(node.id, node);
      if (node.state === 'stale' || node.raw?.stale) affected.add(node.id);
    };
    function add(map, a, b, value) {
      if (!map.has(a)) map.set(a, new Map());
      map.get(a).set(b, value);
    }
    function link(from, to, kind = 'use', pin = null) {
      if (from === to || !nodes.has(from) || !nodes.has(to)) return;
      const node = nodes.get(from);
      const mismatch = (pin?.rev != null && node.rev != null && text(pin.rev) !== text(node.rev)) ||
        (pin?.sha && node.sha && pin.sha !== node.sha);
      const invalid = mismatch || outgoing.get(from)?.get(to)?.invalid || false;
      const edge = { from, to, kind, invalid };
      if (invalid) affected.add(to);
      add(outgoing, from, to, edge);
      add(incoming, to, from, edge);
      return !invalid;
    }
    function derive(id, refs) {
      for (const ref of refs) {
        const parent = idOf(ref);
        if (id === parent || items.get(parent)?.type !== 'card') continue;
        add(up, id, parent, ref);
        add(down, parent, id, ref);
      }
    }
    function goal(rev) {
      const historic = rev != null && project.rev != null && rev !== project.rev;
      const id = historic ? goalId + ':R' + rev : goalId;
      if (!nodes.has(id) && (project.id || project.goal || project.name || rev != null)) {
        put({ id, type: 'goal', kind: '项目目标', state: historic ? '历史版' : 'active',
          title: text(project.name) || '项目目标', code: '目标' + (rev != null ? ' R' + rev : ''),
          summary: historic ? '本轮使用历史目标，现行版本为 R' + project.rev + '。' : text(project.goal) });
      }
      return id;
    }
    goal(project.rev);
    for (const r of runs) {
      const steps = records(r.steps);
      for (const step of steps) jobs.set(step.id, { step, run: r });
      const live = steps.find((s) => s.state === r.state && s.live) || steps.find((s) => s.live);
      put({ id: r.id, type: 'run', kind: '工作', code: text(r.code) || shortCode(r.id),
        title: text(r.task || r.title || r.name || steps[0]?.title) || '未命名工作',
        state: text(r.state || live?.state || steps.at(-1)?.state), raw: r,
        summary: text(live?.live) || text(r.accept), reason: names(r.reasons), runId: r.id });
      link(goal(r.goalRev ?? steps[0]?.coreGoalRev ?? project.rev), r.id);
    }
    for (const c of records(opts.cards)) {
      const [layer, kind] = kinds.get(c.kind) || ['pending', '待整理'];
      const state = c.state === 'retired' ? 'retired' : c.stale ? 'stale' : text(c.state);
      const item = { id: c.id, code: text(c.code) || shortCode(c.id), type: 'card', kind, layer, state,
        library: c.library === 'personal' || /^M\d{3,}$/.test(c.code || '') ? 'personal' : 'project',
        title: text(c.title) || text(c.excerpt || c.body).slice(0, 100) || '未命名知识',
        summary: text(c.excerpt || c.body), reason: names(c.staleReasons), rev: c.rev,
        runId: jobs.get(jobId(c))?.run.id, materialId: reviewId(c), raw: c };
      cards.push(item);
      if (item.runId) extracted.add(item.runId);
      if (Object.hasOwn(counts, state)) counts[state]++;
      if (state === 'retired') continue;
      items.set(item.id, item);
      put(item);
    }

    // Pins may precede the asynchronous load of full review records. Keep their real
    // IDs navigable, but only loaded reviews can contribute actual parameter values.
    function drawing(pin) {
      const id = idOf(pin);
      if (id && !nodes.has(id)) {
        pin = drawings.get(id) || pin;
        const code = pin.major ? '图纸 V' + pin.major : shortCode(id);
        put({ id, code, type: 'material', kind: '图纸版本', materialId: id, rev: pin.rev, sha: pin.sha,
          title: text(pin.subject || pin.title) || '图纸版本', raw: pin,
          state: pin.sourceCurrent === false || pin.stale ? 'stale' : text(pin.state),
          summary: text(pin.summary), runId: jobs.get(jobId(pin))?.run.id });
      }
      return id;
    }
    for (const m of materials) drawing(m);
    for (const c of cards) {
      if (c.state === 'retired') continue;
      const refs = array(c.raw.refs);
      derive(c.id, refs);
      for (const ref of refs) link(idOf(ref), c.id, 'use', ref);
      link(c.runId, c.id, 'output');
      if (c.materialId) {
        const pin = drawingPin(text(c.raw.sourceKey).replace(/^review\|/, ''));
        link(drawing(c.materialId), c.id, 'review', pin.id === c.materialId ? pin : null);
      }
    }
    for (const d of records(opts.demands)) {
      put({ id: d.id, type: 'demand', kind: '协同需求', state: text(d.state), raw: d,
        code: text(d.code) || shortCode(d.id), title: text(d.title) || '协同需求',
        summary: text(d.deliveryNote || d.body || d.acceptance) });
      for (const pin of [d.targetMaterial, d.sourceMaterial]) link(drawing(pin), d.id, 'review', pin);
      link(d.id, drawing(d.resolvedMaterial), 'loop');
    }
    for (const r of runs) {
      for (const s of array(r.steps)) {
        if (!s) continue;
        for (const ref of frozen(s)) {
          const id = idOf(ref);
          link(id, r.id, 'use', ref);
          if (r === run && items.has(id)) current.add(id);
        }
        const basis = drawingPin(s.coreBasis);
        if (basis.id && link(drawing(basis.id), r.id, 'use', basis) && r === run) inputs.add(basis.id);
        link(idOf(s.coreDemand), r.id);
      }
      if (!r.stale && !['failed', 'stopped'].includes(r.state) && !extracted.has(r.id)) {
        const id = 'potential:' + r.id;
        put({ id, code: '潜在知识', title: '尚未提炼', type: 'potential', kind: '潜在知识',
          state: 'potential', runId: r.id, summary: '这轮工作还没有提取出知识卡。' });
        link(r.id, id, 'maybe');
      }
    }
    for (const m of materials) {
      const source = jobs.get(jobId(m));
      const node = nodes.get(m.id), diff = comparisonOf(m);
      link(source?.run.id, m.id, 'output');
      link(drawing(diff?.baseId), m.id);
      if (['returned', 'retired', 'rejected', 'archived', 'sandbox'].includes(m.state) ||
          (m.state === 'approved' && m.isCurrent === false)) continue;
      const used = inputs.has(m.id) || !!(run && source?.run === run);
      const refs = source ? frozen(source.step) : [];
      let number = 0;
      for (const row of parameterRows(m)) {
        const id = 'parameter:' + m.id + ':' + row.name;
        const before = text(row.before), after = text(row.after ?? row.value), unit = text(row.unit);
        const value = (before ? before + ' → ' : '') + (after || '未提供') + (unit ? ' ' + unit : '');
        const param = { id, layer: 'parameter', type: 'parameter', kind: '结构参数', name: row.name,
          code: (m.major ? 'V' + m.major + ' · ' : '') + 'P' + ++number, title: row.name + ' = ' + value,
          summary: [caption(node), text(row.why || row.detail)].filter(Boolean).join(' · '),
          state: node.state, runId: source?.run.id, materialId: m.id, used };
        items.set(id, param);
        derive(id, refs);
        if (used) current.add(id);
      }
    }
    // Affected descendants are a visual dependency trace, never a change of card state.
    for (const id of affected) {
      for (const edge of outgoing.get(id)?.values() || []) {
        if (edge.kind !== 'maybe') affected.add(edge.to);
      }
    }
    const used = walk(current, up);
    return { nodes, items, cards, run, materials, counts, up, down, incoming, outgoing, affected, used };
  }

  const branchDefs = [
    ['goal', '目标与规范', -1, 'use'], ['evidence', '依据与经验', -1, 'loop'],
    ['upstream', '上游工作与图纸', -1, 'use'], ['drawings', '图纸版本', 1, 'output'],
    ['output', '产出知识', 1, 'output'], ['demand', '协同需求', 1, 'review'], ['impact', '受影响工作', 1, 'loop'],
  ];
  const edgeLabels = { use: '引用', output: '产出', review: '审阅意见', loop: '回传', invalid: '失效传导', maybe: '可能产出' };
  const tones = { use: 'cyan', output: 'mint', review: 'amber', loop: 'violet', invalid: 'red', maybe: 'muted' };

  function category(n, side) {
    if (side < 0) {
      if (n.type === 'goal' || n.raw?.kind === 'rule' || n.layer === 'target') return 'goal';
      if (['run', 'material', 'demand'].includes(n.type)) return 'upstream';
      return 'evidence';
    }
    if (n.type === 'material') return 'drawings';
    if (n.type === 'demand') return 'demand';
    return n.type === 'run' ? 'impact' : 'output';
  }

  function edgeKind(data, edge) {
    if (edge.kind === 'maybe') return 'maybe';
    if (edge.invalid || data.affected.has(edge.from) ||
        (data.affected.has(edge.to) && data.incoming.get(edge.to)?.size === 1)) return 'invalid';
    return edge.kind;
  }

  // Prototype E: shortest distance is undirected. The direction of the first edge
  // fixes the side. Category labels never consume a hop.
  function neighborhood(data, focus, folded, capacity) {
    const groups = branchDefs.map(([key, name, side, tone]) => ({
      key, name, side, tone, folded: folded.has(key), roots: [], rows: [], count: 0, draft: 0, stale: 0,
    }));
    const first = new Map(), second = new Map();
    const neighbors = (id, visit) => {
      for (const [key, edge] of data.incoming.get(id) || []) visit(key, edge, -1);
      for (const [key, edge] of data.outgoing.get(id) || []) visit(key, edge, 1);
    };
    neighbors(focus, (id, edge, side) => {
      if (first.has(id)) return;
      const branch = category(data.nodes.get(id), side), g = groups.find((b) => b.key === branch);
      if (edgeKind(data, edge) === 'invalid') g.tone = 'invalid';
      const row = { id, branch, side, hop: 1, parent: focus, children: [], shown: [] };
      first.set(id, row);
      g.roots.push(row);
    });
    const branches = groups.filter((g) => g.roots.length);
    for (const g of branches) {
      if (g.roots.every((r) => data.nodes.get(r.id).type === 'potential')) g.tone = 'maybe';
      for (const row of g.roots) {
        neighbors(row.id, (id) => {
          if (id === focus || first.has(id)) return;
          // A shared second-hop node belongs to the first *open* parent. Count it once.
          if (!second.has(id) || folded.has(second.get(id).branch)) second.set(id, row);
        });
      }
    }
    for (const [id, row] of second) row.children.push(id);
    const visible = new Set([focus]);
    for (const g of branches) {
      for (const row of g.roots) {
        for (const id of [row.id, ...row.children]) {
          g.count++;
          const item = data.nodes.get(id);
          if (item.state === 'draft') g.draft++;
          if (item.state === 'stale') g.stale++;
        }
      }
    }
    // Bound the SVG even for a hub with thousands of links. Give each open
    // category a row before adding siblings, then children. All direct links
    // remain reachable in the paged focus inspector.
    for (const side of [-1, 1]) {
      const list = branches.filter((g) => g.side === side && !g.folded);
      let room = capacity;
      for (let i = 0; room && list.some((g) => g.roots[i]); i++) {
        for (const g of list) {
          const row = g.roots[i];
          if (!room || !row) continue;
          g.rows.push(row);
          visible.add(row.id);
          room--;
        }
      }
      for (const g of list) {
        for (const row of g.rows) {
          row.shown = row.children.slice(0, room + 1);
          for (const child of row.shown) visible.add(child);
          room -= Math.max(0, row.shown.length - 1);
        }
      }
    }
    const edges = [];
    for (const id of visible) {
      for (const edge of data.outgoing.get(id)?.values() || []) if (visible.has(edge.to)) edges.push(edge);
    }
    return { branches, edges, hidden: data.nodes.size + data.counts.retired - visible.size };
  }

  // Allocate a separate horizontal band to each generation, then centre each
  // first-hop node on its own subtree. No force simulation or random coordinates.
  function branchLayout(network, focus, w, h) {
    const mini = w < 675, u = Math.min(w / (mini ? 390 : 910), mini ? 1.55 : 1.32);
    const s = clamp(u, 0.84, 1.08), size = (small, large) => (mini ? small : large) * u;
    const cw = size(62, 132), firstW = size(48, 106), lastW = size(41, 92);
    const firstH = (mini ? 42 : 54) * s, lastH = (mini ? 38 : 46) * s;
    const gap = (mini ? 8 : 12) * s, available = h - 38;
    const locations = new Map(), labels = new Map();
    locations.set(focus, { x: 0, y: 0, w: cw, h: (mini ? 59 : 74) * s, hop: 0, side: 0, mini });
    for (const side of [-1, 1]) {
      const list = network.branches.filter((g) => g.side === side);
      if (!list.length) continue;
      const outer = list.some((g) => g.rows.some((row) => row.shown.length));
      const x2 = size(186, 438) - lastW / 2;
      const x1 = outer ? x2 - lastW / 2 - size(10, 24) - firstW / 2 : size(146, 332);
      const endX = x1 - firstW / 2 - size(9, 23);
      let total = 0, spaces = list.length - 1;
      for (const g of list) {
        for (const row of g.rows) row.height = Math.max(firstH, row.shown.length * (lastH + gap) - gap);
        const inner = Math.max(0, g.rows.length - 1);
        spaces += inner;
        g.height = Math.max((mini ? 47 : 44) * s, g.rows.reduce((n, row) => n + row.height, 0) + inner * gap);
        total += g.height;
      }
      total += (list.length - 1) * gap * 1.6;
      const fit = Math.min(1, available / total);
      const extra = spaces ? clamp((available * 0.94 - total) / spaces, 0, 52 * s) : 0;
      let y = -(total + extra * spaces) / 2;
      for (const g of list) {
        const ys = [];
        let offset = y;
        for (const row of g.rows) {
          const cy = offset + row.height / 2;
          ys.push(cy);
          locations.set(row.id, { x: side * x1, y: cy * fit, w: firstW, h: firstH * fit,
            hop: 1, side, parent: focus, branch: g.key, mini });
          row.shown.forEach((id, i) => {
            const dy = (i - (row.shown.length - 1) / 2) * (lastH + gap);
            locations.set(id, { x: side * x2, y: (cy + dy) * fit, w: lastW, h: lastH * fit,
              hop: 2, side, parent: row.id, branch: g.key, mini });
          });
          offset += row.height + gap + extra;
        }
        const mid = ys.length ? (ys[0] + ys.at(-1)) / 2 : y + g.height / 2;
        const labelW = mini ? 34 * u : Math.min(endX - cw / 2 - 24 * u, (g.name.length * 13 + 16) * u);
        const extend = g.folded ? size(46, 44) : 0;
        labels.set(g.key, { ...g, x: side * (endX - labelW / 2 + extend / 2), y: mid * fit,
          w: labelW + extend, h: (mini ? 45 : g.folded ? 43 : 34) * s * fit, mini });
        y += g.height + extra * Math.max(0, g.rows.length - 1) + gap * 1.6 + extra;
      }
    }
    return { locations, labels };
  }

  function curve(a, b) {
    const dx = (b[0] - a[0]) * 0.48;
    return 'M' + a + 'C' + (a[0] + dx) + ' ' + a[1] + ' ' + (b[0] - dx) + ' ' + b[1] + ' ' + b;
  }

  function route(line, points, labels, focus, height) {
    const card = (p, dir) => [p.x + dir * (p.w / 2 + 1), p.y];
    const port = (p, outer) => [p.x + (outer ? 1 : -1) * p.side * (p.w / 2 + (outer && !p.mini ? 7 : 0)),
      p.y + (p.mini || p.folded ? 0 : p.h / 4)];
    if (line.trunk) {
      const p = labels.get(line.trunk);
      return curve(card(points.get(focus), p.side), port(p, false));
    }
    const a = points.get(line.from), b = points.get(line.to);
    if (line.from === focus) return curve(port(labels.get(b.branch), true), card(b, -b.side));
    if (line.to === focus) return curve(card(a, -a.side), port(labels.get(a.branch), true));
    if (a.hop !== b.hop && a.side === b.side) {
      const dir = a.hop < b.hop ? a.side : -a.side;
      return curve(card(a, dir), card(b, -dir));
    }
    const start = card(a, a.side), end = card(b, b.side);
    const pad = a.mini ? 4 : 10, x1 = start[0] + a.side * pad, x2 = end[0] + b.side * pad;
    if (a.side === b.side) return 'M' + start + 'C' + x1 + ' ' + a.y + ' ' + x2 + ' ' + b.y + ' ' + end;
    // A cross-link at the edge keeps the centre free of passing lines.
    const y = (a.y + b.y >= 0 ? 1 : -1) * (height / 2 - 9);
    return 'M' + start + 'H' + x1 + 'V' + y + 'H' + x2 + 'V' + b.y + 'L' + end;
  }

  const graphemes = new Intl.Segmenter(undefined, { granularity: 'grapheme' });

  // Measure on the attached SVG so font fallback, weight and tabular digits
  // match the painted label. Only cut at the end of a complete grapheme.
  function fitText(node, str, width, size = 0) {
    const value = str.replace(/\s+/g, ' ');
    node.textContent = value;
    const length = node.getComputedTextLength();
    if (length <= width) return;
    if (size > 8.5) {
      // Leave a fractional pixel for glyph rounding to avoid truncating a fitted code.
      node.setAttribute('font-size', Math.max(8.5, size * (width - 0.25) / length));
      if (node.getComputedTextLength() <= width) return;
    }
    const parts = graphemes.segment(value);
    let lo = 0, hi = value.length;
    while (lo < hi) {
      const { index, segment } = parts.containing(Math.floor((lo + hi) / 2));
      const end = index + segment.length;
      node.textContent = value.slice(0, end) + '…';
      if (node.getComputedTextLength() <= width) lo = end;
      else hi = index;
    }
    node.textContent = value.slice(0, lo) + '…';
    if (node.getComputedTextLength() > width) node.textContent = '';
  }

  function drawBranch(parent, g, colors) {
    const { w, h, name, folded, mini, side, count } = g;
    const badges = ['stale', 'draft'].filter((key) => g[key]);
    const title = (folded ? '展开' : '收起') + name + '，' + count + ' 个节点' +
      badges.map((key) => '，' + states[key] + ' ' + g[key]).join('');
    const group = svg(parent, 'g', { class: 'ck-branch', 'data-branch': g.key, 'data-label': name, 'data-count': count,
      'data-side': side < 0 ? 'left' : 'right', role: 'button', tabindex: 0, 'aria-label': title,
      'aria-expanded': !folded, 'text-anchor': 'middle', fill: colors[tones[g.tone]] });
    svg(group, 'title', {}, title);
    svg(group, 'rect', { x: -4, y: -3, width: w + 8, height: h + 6, fill: 'transparent', rx: 7 });
    if (folded || mini) {
      svg(group, 'rect', { width: w, height: h, rx: 7, fill: colors.panel, stroke: colors[tones[g.tone]], 'stroke-opacity': 0.72 });
    }
    if (folded) {
      const fs = Math.min(mini ? 11 : 13, w / (name.length + 0.6), h * 0.34);
      svg(group, 'text', { x: w / 2, y: h * 0.405, 'font-size': fs }, name);
      const entries = ['+' + count, ...badges.map((key) => '● ' + g[key])];
      const size = Math.min(fs, (w - 6) / (entries.join(' ').length * 0.7));
      const spacing = w / entries.length;
      entries.forEach((value, i) => {
        const key = badges[i - 1], pos = spacing * (i + 0.5);
        const badge = svg(group, 'g', key ? { 'data-badge': key, 'data-count': g[key],
          'aria-label': states[key] + ' ' + g[key], fill: colors[key === 'stale' ? 'red' : 'amber'] } : { fill: colors.fg });
        if (key) svg(badge, 'circle', { cx: pos - size * 0.57, cy: h * 0.73, r: size * 0.3 });
        svg(badge, 'text', { x: pos + (key ? size * 0.34 : 0), y: h * 0.73 + size * 0.35, 'font-size': size },
          key ? g[key] : value);
      });
    } else if (mini) {
      const lines = { goal: ['目标', '与规范'], evidence: ['依据', '与经验'], upstream: ['上游', '工作与', '图纸'],
        drawings: ['图纸', '版本'], output: ['产出', '知识'], demand: ['协同', '需求'], impact: ['受影响', '工作'] }[g.key];
      const fs = Math.min(12, w * 0.293, h / (lines.length + 1.45));
      [...lines, '−'].forEach((value, i) => svg(group, 'text',
        { x: w / 2, y: h / 2 + (i - lines.length / 2 + 0.32) * fs * 1.12, 'font-size': fs }, value));
    } else {
      const x = side < 0 ? 0 : w, y = h * 0.75;
      const fs = Math.min(h * 0.395, (w - 10) / name.length);
      svg(group, 'path', { d: 'M0 ' + y + 'H' + w, stroke: colors[tones[g.tone]], 'stroke-width': 1.6 });
      svg(group, 'text', { x: w / 2 - side * 2, y: h * 0.53, 'font-size': fs }, name);
      svg(group, 'circle', { cx: x, cy: y, r: 7.5, stroke: colors[tones[g.tone]], fill: colors.panel });
      svg(group, 'text', { x, y: y + 4.25, 'font-size': 13 }, '−');
    }
    return group;
  }

  function drawNode(parent, n, p, colors, affected, canInspect) {
    const { w, h, hop, mini } = p;
    const main = hop === 0, small = mini && !main;
    const potential = n.type === 'potential';
    const inspect = n.type === 'material' && canInspect;
    const tint = affected ? 'red' : ['draft', 'proposed', 'candidate'].includes(n.state) ? 'amber'
      : n.type === 'run' ? 'cyan' : potential || n.layer === 'experience' ? 'violet' : 'mint';
    const stroke = colors[tint];
    const title = (n.library ? libraryNames[n.library] + '知识 · ' : '') + caption(n) + ' · ' + label(n) +
      (affected ? ' · 需追溯依据' : '') + (inspect ? ' · 打开对照' : '');
    const group = svg(parent, 'g', {
      class: 'ck-node' + (main ? ' ck-focus' : '') + (affected ? ' ck-affected' : ''),
      role: 'button', tabindex: 0, 'aria-label': title, 'aria-pressed': main, 'data-id': n.id,
      'data-ck': inspect ? 'inspect' : 'focus', 'data-type': n.type, 'data-state': n.state,
      'data-hop': hop, 'data-side': p.side < 0 ? 'left' : p.side > 0 ? 'right' : 'center',
      'data-parent': p.parent || '', 'data-branch': p.branch || '', 'text-anchor': mini ? 'middle' : 'start',
    });
    svg(group, 'title', {}, title);
    if (main) svg(group, 'rect', { x: -5, y: -5, width: w + 10, height: h + 10, rx: 13, fill: stroke, opacity: 0.15 });
    const rect = svg(group, 'rect', { class: 'ck-node-card', width: w, height: h, rx: mini ? 6 : 9, stroke,
      'stroke-width': main ? 2 : 1.2, 'stroke-opacity': main ? 1 : 0.82, fill: colors.panel });
    if (potential) rect.setAttribute('stroke-dasharray', '5 4');
    if (main) svg(group, 'rect', { width: w, height: h, rx: 9, fill: stroke, opacity: 0.12 });
    // In narrow nodes the library needs its own row to leave room for the full card code.
    const stacked = n.library && w < 64;
    const codeSize = Math.min(small ? 11 : main ? 13 : 12, h * (stacked ? 0.22 : 0.26), w * 0.24);
    const titleSize = Math.min(small ? 11.5 : main && !mini ? 15 : 13, h * (stacked ? 0.22 : 0.305), w * 0.26);
    const pad = mini ? 3 : n.library ? 6 : 8, x = mini ? w / 2 : pad;
    const showAim = inspect && !main && !mini;
    const status = main || ['stale', 'draft', 'proposed', 'candidate'].includes(n.state) ? label(n) : '';
    const code = small && n.type === 'material' && n.raw.major ? 'V' + n.raw.major
      : small && potential ? '潜在' : n.code;
    const top = h * (stacked ? 0.18 : 0.29) + codeSize * 0.35;
    const number = svg(group, 'text', { x, y: top, fill: stroke, 'font-size': codeSize, 'font-weight': 650 });
    let codeRoom = w - 2 * pad;
    if (n.library) {
      const size = Math.min(11, codeSize), width = size * 2.5;
      const cx = stacked ? w / 2 : w - pad - width / 2, cy = h * (stacked ? 0.5 : 0.29);
      const mark = svg(group, 'g', { class: 'ck-library-badge', 'data-library': n.library, fill: 'currentColor' });
      svg(mark, 'rect', { x: cx - width / 2, y: cy - size * 0.65, width, height: size * 1.3, rx: 3, opacity: 0.13 });
      svg(mark, 'text', { x: cx, y: cy + size * 0.35, 'font-size': size, 'text-anchor': 'middle' }, libraryNames[n.library]);
      if (!stacked) {
        codeRoom -= width + 4;
        if (mini) number.setAttribute('x', pad + codeRoom / 2);
      }
    }
    if (!mini && status) {
      const state = svg(group, 'text', { x: pad + codeRoom, y: top, fill: n.state === 'asking' ? colors.amber : stroke,
        'font-size': codeSize - 0.7, 'text-anchor': 'end' }, status);
      const reserve = state.getComputedTextLength() + 5;
      if (codeRoom - reserve >= (n.library ? 26 : codeSize * 2)) codeRoom -= reserve;
      else state.remove();
    }
    fitText(number, code, codeRoom, codeSize);
    const name = svg(group, 'text', { x, y: h * (stacked ? 0.82 : 0.7) + titleSize * 0.34, fill: colors.fg,
      'font-size': titleSize, 'font-weight': main ? 650 : 500 });
    fitText(name, n.title, w - 2 * pad - (showAim ? 18 : 0));
    if (showAim) {
      // Keep the target in the lower row as crowded branches compress vertically.
      const scale = Math.min(1, h / 46);
      const aim = svg(group, 'g', { 'data-ck': 'focus', 'data-id': n.id, tabindex: 0, role: 'button',
        'aria-label': '聚焦' + caption(n), transform: 'translate(' + (w - 14) + ' ' + h * 0.7 + ') scale(' + scale + ')' });
      svg(aim, 'title', {}, '聚焦图纸，查看上下游');
      svg(aim, 'circle', { r: 10, fill: colors.panel, stroke: colors.line });
      svg(aim, 'circle', { r: 5, fill: 'none', stroke: colors.fg });
      svg(aim, 'circle', { r: 2, fill: colors.fg });
    }
    return group;
  }

  function diagram(pane, listen, activate) {
    const uid = 'ck-marker-' + ++sequence + '-';
    const bar = el('div', 'ck-map-bar'), hidden = el('span'), fold = button('fold', '全部收起', 'ck-link');
    bar.append(el('span', 'ck-map-caption', '两跳关系'), hidden, fold);
    const dirs = el('div', 'ck-directions');
    dirs.append(el('span', '', '← 用到了什么'), el('span', '', '产出了什么 →'));
    const stage = el('div', 'ck-stage'), footer = el('div', 'ck-map-foot');
    const chart = svg(stage, 'svg', { class: 'ck-graph', role: 'group', tabindex: 0,
      'aria-label': '设计演进图。拖动或方向键平移，滚轮、双指或加减键缩放，按 0 复位。' });
    const legend = el('div', 'ck-legend'), tools = el('div', 'ck-zoom');
    for (const [key, name] of Object.entries(edgeLabels)) {
      const sample = el('span', '', name);
      sample.dataset.kind = key;
      sample.style.setProperty('--ck-tone', 'var(--ck-' + tones[key] + ')');
      legend.append(sample);
    }
    for (const [action, title, content] of [['minus', '缩小', '−'], ['reset', '复位缩放与平移', '100%'], ['plus', '放大', '＋']]) {
      const control = button(action, content);
      control.title = title;
      control.setAttribute('aria-label', title);
      tools.append(control);
    }
    footer.append(legend, tools);
    pane.append(bar, dirs, stage, footer);

    let width = 0, height = 0, frame = 0, camera, active = false;
    let view = { x: 0, y: 0, z: 1 }, previous = new Map(), oldLabels = new Map();
    const pointers = new Map();
    const move = (values) => {
      if (values) view = { ...values };
      if (camera) camera.setAttribute('transform',
        'translate(' + (width / 2 + view.x) + ' ' + (height / 2 + view.y) + ') scale(' + view.z + ')');
      tools.children[1].textContent = Math.round(100 * view.z) + '%';
    };
    const zoom = (factor, x = 0, y = 0) => {
      const z = clamp(view.z * factor, 0.55, 4);
      move({ x: x - (x - view.x) * z / view.z, y: y - (y - view.y) * z / view.z, z });
    };
    function reset() { move({ x: 0, y: 0, z: 1 }); }
    function gesture() {
      const [a, b] = pointers.values();
      return b ? { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, d: Math.hypot(b.y - a.y, b.x - a.x) } : a;
    }
    listen(chart, 'pointerdown', (event) => {
      if (event.button || pointers.size > 1 || (!pointers.size && event.target.closest('[role=button]'))) return;
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (event.isTrusted) chart.setPointerCapture(event.pointerId);
      chart.classList.add('ck-grab');
    });
    listen(chart, 'pointermove', (event) => {
      if (!pointers.has(event.pointerId)) return;
      const old = gesture();
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      const now = gesture();
      view.x += now.x - old.x;
      view.y += now.y - old.y;
      if (old.d && now.d) {
        const rect = chart.getBoundingClientRect();
        zoom(now.d / old.d, now.x - rect.x - width / 2, now.y - rect.y - height / 2);
      } else move();
    });
    function cancelGesture() {
      for (const id of pointers.keys()) {
        if (chart.hasPointerCapture(id)) chart.releasePointerCapture(id);
      }
      pointers.clear();
      chart.classList.remove('ck-grab');
    }
    listen(chart, 'pointercancel', cancelGesture);
    for (const name of ['pointerup', 'lostpointercapture']) {
      listen(chart, name, (event) => {
        pointers.delete(event.pointerId);
        if (!pointers.size) chart.classList.remove('ck-grab');
      });
    }
    listen(chart, 'wheel', (event) => {
      event.preventDefault();
      const rect = chart.getBoundingClientRect();
      const change = clamp(event.deltaY * (event.deltaMode ? 16 : 1), -350, 350);
      zoom(Math.exp(-change * 0.0018), event.clientX - rect.x - width / 2, event.clientY - rect.y - height / 2);
    }, { passive: false });
    listen(chart, 'keydown', (event) => {
      const key = event.key, hit = event.target.closest('[data-ck],.ck-branch');
      if (hit && (key === 'Enter' || key === ' ')) {
        event.preventDefault();
        activate(hit);
      } else if (['+', '=', '-', '0'].includes(key)) {
        event.preventDefault();
        if (key === '0') reset();
        else zoom(key === '-' ? 1 / 1.2 : 1.2);
      } else if (key.startsWith('Arrow')) {
        event.preventDefault();
        view.x += key === 'ArrowLeft' ? -32 : key === 'ArrowRight' ? 32 : 0;
        view.y += key === 'ArrowUp' ? -32 : key === 'ArrowDown' ? 32 : 0;
        move();
      }
    });

    function draw(data, focus, folded, inspect, animate) {
      cancelAnimationFrame(frame);
      chart.removeAttribute('aria-busy');
      active = true;
      width = chart.clientWidth;
      height = chart.clientHeight;
      if (width < 1 || height < 40) return [];
      const prior = chart.contains(document.activeElement) ? document.activeElement : null;
      const style = getComputedStyle(pane), colors = {};
      const secondaryOpacity = document.documentElement.dataset.theme === 'light' ? 0.92 : 0.76;
      for (const key of ['panel', 'line', 'fg', 'mint', 'cyan', 'amber', 'violet', 'red', 'muted']) {
        colors[key] = style.getPropertyValue('--ck-' + key).trim();
      }
      chart.replaceChildren();
      const defs = svg(chart, 'defs');
      for (const [kind, tone] of Object.entries(tones)) {
        const marker = svg(defs, 'marker', { id: uid + kind, markerWidth: 7, markerHeight: 7,
          refX: 6.5, refY: 3.5, orient: 'auto', markerUnits: 'userSpaceOnUse' });
        svg(marker, 'path', { d: 'M0 0L7 3.5 0 7 1.6 3.5Z', fill: colors[tone] });
      }
      camera = svg(chart, 'g', { class: 'ck-camera' });
      move();
      const net = focus ? neighborhood(data, focus, folded, clamp(Math.floor(height / 42), 7, 16))
        : { hidden: 0, branches: [], edges: [] };
      hidden.textContent = '+' + net.hidden + ' 个未展开';
      hidden.title = '包括两跳外、折叠、已撤回和超出画布容量的节点';
      fold.textContent = folded.size ? '全部展开' : '全部收起';
      fold.disabled = !net.branches.length;
      if (!focus) {
        svg(camera, 'text', { 'text-anchor': 'middle', fill: colors.muted }, '暂无设计演进记录');
        return [];
      }
      const { locations, labels } = branchLayout(net, focus, width, height);
      for (const side of [-1, 1]) {
        if (!net.branches.some((g) => g.side === side)) {
          svg(camera, 'text', { 'text-anchor': 'middle', fill: colors.muted, x: side * width * 0.31,
            'font-size': width < 675 ? 10 : 12 }, side < 0 ? '暂无上游依据' : '暂无下游产出');
        }
      }
      const edges = svg(camera, 'g', { class: 'ck-edges' }), paths = [], entries = [];
      function line(kind, edge) {
        const trunk = edge.trunk;
        const path = svg(edges, 'path', { class: 'ck-edge' + (trunk ? ' ck-trunk' : ''), 'data-kind': kind,
          stroke: colors[tones[kind]], 'stroke-width': trunk ? 2.4 : 1.55 });
        if (kind === 'maybe') path.setAttribute('stroke-dasharray', '5 5');
        if (trunk) path.dataset.trunk = trunk;
        else {
          path.dataset.from = edge.from;
          path.dataset.to = edge.to;
          path.setAttribute('marker-end', 'url(#' + uid + kind + ')');
          svg(path, 'title', {}, data.nodes.get(edge.from).code + ' → ' + edgeLabels[kind] + ' → ' + data.nodes.get(edge.to).code);
        }
        paths.push({ ...edge, path });
      }
      for (const g of labels.values()) line(g.tone, { trunk: g.key });
      for (const edge of net.edges) line(edgeKind(data, edge), edge);

      let restore;
      const points = new Map(), branches = new Map();
      for (const [key, end] of labels) {
        const group = drawBranch(camera, end, colors);
        entries.push({ key, group, end, start: oldLabels.get(key), positions: branches });
        if (prior?.classList.contains('ck-branch') && prior.dataset.branch === key) restore = group;
      }
      for (const [key, end] of locations) {
        const group = drawNode(camera, data.nodes.get(key), end, colors, data.affected.has(key), inspect);
        entries.push({ key, group, end, start: previous.get(key), positions: points });
        if (prior && !prior.classList.contains('ck-branch') && key === focus) restore = group;
      }
      const startTime = performance.now();
      const duration = animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 325 : 0;
      if (duration) chart.setAttribute('aria-busy', 'true');
      function tick(time) {
        const t = duration ? clamp((time - startTime) / duration, 0, 1) : 1;
        const mix = t * t * (3 - 2 * t);
        for (const { key, group, start, end, positions } of entries) {
          const now = t === 1 ? end : { ...end };
          if (t < 1) {
            for (const k of ['x', 'y', 'w', 'h']) {
              const from = start?.[k] ?? end[k] * 0.72;
              now[k] = from + (end[k] - from) * mix;
            }
          }
          positions.set(key, now);
          group.setAttribute('transform', 'translate(' + (now.x - now.w / 2) + ' ' + (now.y - now.h / 2) +
            ') scale(' + now.w / end.w + ' ' + now.h / end.h + ')');
          const opacity = end.hop === 2 && !data.affected.has(key) ? secondaryOpacity : 1;
          group.setAttribute('opacity', (start ? 1 : 0.2 + 0.8 * mix) * opacity);
        }
        for (const path of paths) path.path.setAttribute('d', route(path, points, branches, focus, height));
        if (t < 1) frame = requestAnimationFrame(tick);
        else chart.removeAttribute('aria-busy');
      }
      tick(startTime);
      previous = points;
      oldLabels = branches;
      if (prior) (restore || chart).focus({ preventScroll: true });
      return [...labels.keys()];
    }
    function pause() {
      active = false;
      cancelAnimationFrame(frame);
      chart.removeAttribute('aria-busy');
      cancelGesture();
    }
    return { draw, move, reset, zoom, pause, cancelGesture, stage, camera: () => ({ ...view }),
      resized: () => active && (width !== chart.clientWidth || height !== chart.clientHeight) };
  }

  function layerView() {
    const context = el('div', 'ck-context');
    const body = el('div', 'ck-body'), stack = el('div', 'ck-layers'), strip = el('div', 'ck-detail');
    strip.setAttribute('aria-live', 'polite');
    const library = el('section', 'ck-library'), libraryHead = el('div', 'ck-library-head');
    const count = el('span', 'ck-num'), search = el('input'), filter = el('select');
    search.type = 'search';
    search.placeholder = '搜索编号、标题、内容或标签';
    search.setAttribute('aria-label', '搜索全部知识');
    filter.setAttribute('aria-label', '按知识状态筛选');
    for (const value of ['all', 'active', 'draft', 'stale', 'retired']) {
      const option = el('option', '', states[value] || '全部状态');
      option.value = value;
      filter.append(option);
    }
    const title = el('h3', '', '全部知识');
    title.append(count);
    libraryHead.append(title, search, filter);
    const list = el('div', 'ck-list');
    library.append(libraryHead, list);
    body.append(stack, strip, library);
    return { context, body, stack, strip, libraryHead, count, search, filter, list };
  }

  function open(host, initial) {
    if (!host?.replaceChildren) return null;
    mounts.get(host)?.destroy();
    const pmic = document.body.dataset.edition === 'pmic';
    const root = el('section', 'ck-root');
    root.setAttribute('aria-label', pmic ? '依据与变更影响' : '知识');
    const listeners = [];
    let destroyed = false;
    function listen(target, name, handler, config) {
      target.addEventListener(name, handler, config);
      listeners.push(() => target.removeEventListener(name, handler, config));
    }
    let opts = {}, data, view = pmic ? 'evolution' : 'layers', lens = 'current', picked = '', focusId = '', pending = '';
    let page = 0, folded = new Set(), branchKeys = [];
    const history = [], layerPages = new Map(), relationPages = new Map();
    const disclosures = new Map();
    const header = el('header', 'ck-head'), tabs = el('div', 'ck-tabs');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', '知识视图');
    for (const [key, title, path] of [
      ['layers', '知识库', 'M3 4h5q4 0 4 3v14q0-3-4-3H3zM21 4h-5q-4 0-4 3v14q0-3 4-3h5z'],
      ['evolution', '设计演进', 'M4 8v8M6 6h6l5 5M6 18h6l5-5M6 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0M6 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0M22 12a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0'],
    ]) {
      if (pmic && key === 'layers') continue;
      const tab = button('', '', 'ck-tab');
      tab.setAttribute('role', 'tab');
      tab.dataset.ckView = key;
      const icon = svg(tab, 'svg', { viewBox: '0 0 24 24', width: 18, height: 18, 'aria-hidden': true });
      svg(icon, 'path', { d: path, stroke: 'currentColor', 'stroke-width': 1.7, fill: 'none', 'stroke-linejoin': 'round' });
      tab.append(pmic ? '依据与变更影响（设计演进追溯）' : title);
      tabs.append(tab);
    }
    const project = el('span', 'ck-project'), close = button('close', '×', 'ck-close');
    close.setAttribute('aria-label', '关闭知识抽屉');
    close.title = '关闭知识抽屉（Esc）';
    close.dataset.do = 'closeDrawer';
    header.append(tabs, project, close);
    const bar = el('div', 'ck-toolbar'), filters = el('div', 'ck-lenses');
    filters.setAttribute('role', 'group');
    filters.setAttribute('aria-label', '知识视角');
    for (const [key, name] of Object.entries(lenses)) {
      const control = button('', name);
      control.dataset.ckLens = key;
      control.append(el('span', 'ck-num'));
      filters.append(control);
    }
    const { context, body, stack, strip, libraryHead, count, search, filter, list } = pmic ? {} : layerView();
    const historyBar = el('div', 'ck-history');
    const back = button('back', '← 上一个焦点', 'ck-link'), trail = el('nav', 'ck-trail');
    trail.setAttribute('aria-label', '焦点历史');
    historyBar.append(back, trail);
    bar.append(filters);
    if (context) bar.append(context);
    bar.append(historyBar);

    const evolution = el('div', 'ck-evolution'), pane = el('div', 'ck-map'), details = el('aside', 'ck-inspector');
    details.setAttribute('aria-label', '节点详情');
    const graph = diagram(pane, listen, activate);
    evolution.append(pane, details);
    const error = el('div', 'ck-error');
    error.setAttribute('role', 'alert');
    error.hidden = true;
    root.append(header, bar, error);
    if (body) root.append(body);
    root.append(evolution);
    host.replaceChildren(root);

    function has(name) { return typeof opts[name] === 'function'; }
    async function invoke(name, ...args) {
      if (!has(name)) return;
      error.hidden = true;
      try {
        await opts[name](...args);
      } catch {
        if (destroyed) return;
        error.textContent = '未能打开所选内容，请刷新工作台后重试。';
        error.hidden = false;
      }
    }

    function controls() {
      root.dataset.view = view;
      root.dataset.lens = lens;
      root.dataset.focus = view === 'evolution' ? focusId : picked;
      root.dataset.run = data.run?.id || '';
      project.textContent = text(opts.project?.name);
      project.title = project.textContent;
      for (const tab of tabs.children) {
        const selected = tab.dataset.ckView === view;
        tab.setAttribute('aria-selected', selected);
        tab.tabIndex = selected ? 0 : -1;
      }
      for (const b of filters.children) {
        const key = b.dataset.ckLens;
        b.setAttribute('aria-pressed', key === lens);
        const value = key === 'current' ? data.nodes.get(data.run?.id)?.code || '' : data.counts[key];
        b.lastElementChild.textContent = value;
        b.lastElementChild.title = value;
      }
      if (body) context.hidden = body.hidden = view !== 'layers';
      historyBar.hidden = evolution.hidden = view !== 'evolution';
      if (view === 'layers') {
        context.replaceChildren();
        if (picked) context.append(button('clear', '清除选择', 'ck-link'));
        else if (lens === 'current' && data.run) {
          const n = data.nodes.get(data.run.id);
          const link = has('onRun') ? button('run', n.title, 'ck-link', n.id) : el('span', '', n.title);
          link.title = caption(n);
          context.append(link);
        } else context.append(el('span', '', '点击条目，追溯依据和影响'));
      } else {
        back.disabled = !history.length;
        trail.replaceChildren();
        [...history.map((step) => step.id), focusId].forEach((key, i) => {
          const node = data.nodes.get(key);
          if (!node) return;
          if (trail.childElementCount) trail.append(el('span', '', '›'));
          const crumb = button('crumb', node.code, '', i);
          crumb.title = caption(node);
          if (i === history.length) crumb.setAttribute('aria-current', 'location');
          trail.append(crumb);
        });
        trail.scrollLeft = trail.scrollWidth;
      }
    }

    function canAbsorb(item) {
      return item?.library === 'project' && item.state !== 'retired' && has('onAbsorb') &&
        (!has('canAbsorb') || opts.canAbsorb(item.raw));
    }

    function actions(item) {
      const box = el('div', 'ck-actions');
      if (item.type === 'card') {
        if (has('onCard')) box.append(button('card', '详情与版本', '', item.id));
        if (item.state === 'draft' && has('onVerify')) box.append(button('verify', '核对', 'ck-primary', item.id));
        if (canAbsorb(item))
          box.append(button('absorb', '← 吸收到本人知识', '', item.id));
        if (item.state !== 'retired' && item.library === 'personal' && has('onPromote'))
          box.append(button('promote', '转入项目知识 →', '', item.id));
      }
      const source = item.runId || (item.type === 'card' && data.used.has(item.id) ? data.run?.id : '');
      if (source && has('onRun')) box.append(button('run', item.runId ? '查看工作' : '当前工作', '', source));
      if (item.materialId && has('onInspect')) {
        const inspect = button('inspect', '查看对照', 'ck-primary', item.materialId);
        if (item.type === 'parameter') inspect.dataset.name = item.name;
        box.append(inspect);
      }
      if (view === 'layers') {
        const key = item.type === 'parameter' ? item.materialId : item.id;
        box.append(button('trace', '设计演进 →', 'ck-link', key));
      }
      return box;
    }

    // The active view owns just one detail strip or inspector. Measure its
    // clamped fields after layout so short text needs no disclosure control.
    function expandable(parent, fields, label, body = '') {
      const control = button('expand', label, 'ck-link ck-expand');
      const preview = fields[0].textContent;
      for (const field of fields) {
        field.id = 'ck-text-' + ++sequence;
        field.classList.add('ck-clamp');
      }
      control.setAttribute('aria-controls', fields.map((f) => f.id).join(' '));
      control.setAttribute('aria-expanded', 'false');
      control.hidden = true;
      disclosures.set(control, { fields, label, preview, full: body !== preview ? body : '' });
      parent.append(...fields, control);
    }

    function measureDisclosures() {
      for (const [control, { fields, full }] of disclosures) {
        if (control.getAttribute('aria-expanded') === 'true') continue;
        control.hidden = !full && !fields.some((f) => f.scrollHeight > f.clientHeight);
      }
    }

    function toggleDisclosure(control) {
      const { fields, label, preview, full } = disclosures.get(control);
      const expand = control.getAttribute('aria-expanded') !== 'true';
      if (full) fields[0].textContent = expand ? full : preview;
      for (const field of fields) field.classList.toggle('ck-clamp', !expand);
      control.setAttribute('aria-expanded', expand);
      control.textContent = expand ? '收起' : label;
      if (!expand) measureDisclosures();
    }

    function renderStrip(on) {
      disclosures.clear();
      strip.replaceChildren();
      const item = data.items.get(picked);
      if (!item) {
        const desc = lens === 'current'
          ? (data.run ? '已关联 ' + on.size + ' 项依据与参数。' : '暂无工作记录。')
          : lenses[lens] + '知识共 ' + data.counts[lens] + ' 条。';
        strip.append(el('span', '', desc + '选择条目可查看上游依据和下游影响。'));
        if (lens !== 'current' && data.cards.some((c) => c.layer === 'pending' && c.state === lens)) {
          strip.append(button('pending', '查看待整理知识 ↓', 'ck-link'));
        }
        return;
      }
      const info = el('div', 'ck-info'), head = el('strong', '', caption(item));
      if (item.library) head.prepend(libraryBadge(item));
      const refs = data.up.get(picked);
      const basis = [];
      for (const [id, ref] of refs || []) {
        const node = data.items.get(id);
        basis.push(libraryNames[node.library] + ' ' + node.code + (ref?.rev != null ? ' R' + ref.rev : ''));
        if (basis.length === 5) break;
      }
      if (refs?.size > 5) basis.push('另 ' + (refs.size - 5) + ' 条');
      const notes = [item.reason, item.type === 'parameter' ? item.summary : '',
        basis.length ? '直接依据 ' + basis.join('、') : item.type === 'parameter' ? '未找到冻结的知识依据' : '',
        data.down.has(item.id) ? '下游直接引用 ' + data.down.get(item.id).size + ' 项' : ''];
      const note = el('span', '', notes.filter(Boolean).join('　·　') || item.kind);
      head.title = head.textContent;
      note.title = note.textContent;
      expandable(info, [head, note], '展开推导');
      strip.append(info, actions(item));
      measureDisclosures();
    }

    function pager(action, index, total, group = '') {
      const nav = el('div', 'ck-pager');
      const prev = button(action, '上一页', '', index - 1), next = button(action, '下一页', '', index + 1);
      prev.dataset.group = next.dataset.group = group;
      prev.disabled = !index;
      next.disabled = index >= total - 1;
      nav.append(prev, el('span', '', (index + 1) + ' / ' + total), next);
      return nav;
    }

    function renderLayers() {
      const on = picked ? new Set([...walk([picked], data.up), ...walk([picked], data.down)])
        : lens === 'current' ? data.used
        : new Set(data.cards.filter((c) => c.state === lens).map((c) => c.id));
      const oldFocus = stack.contains(document.activeElement) ? document.activeElement.dataset.id : null;
      stack.replaceChildren();
      for (const [i, [key, name, sub]] of layers.entries()) {
        const box = el('section', 'ck-layer'), head = el('div', 'ck-layer-head'), entries = el('div', 'ck-items');
        box.dataset.layer = key;
        head.append(el('span', 'ck-index', '0' + (i + 1)), el('h3', '', name), el('span', 'ck-sub', sub));
        const visible = [];
        let unused = 0;
        for (const item of data.items.values()) {
          if (item.layer !== key) continue;
          if (on.has(item.id) && (item.type !== 'parameter' || item.used || item.id === picked)) visible.push(item);
          else unused++;
        }
        if (unused) {
          const more = el('span', 'ck-more', '+' + unused + ' 条未用');
          more.dataset.count = unused;
          head.append(more);
        }
        box.append(head);
        const total = Math.ceil(visible.length / pageSize);
        const index = clamp(layerPages.get(key) || 0, 0, Math.max(0, total - 1));
        for (const item of visible.slice(index * pageSize, (index + 1) * pageSize)) {
          const b = button('pick', '', 'ck-item ck-on', item.id);
          b.dataset.state = item.state;
          b.setAttribute('aria-pressed', picked === item.id);
          b.title = caption(item) + ' · ' + label(item);
          if (item.type === 'parameter') {
            b.dataset.name = item.name;
            b.dataset.material = item.materialId;
          } else b.append(libraryBadge(item));
          b.append(el('span', 'ck-code', item.code), el('span', 'ck-name', item.title), badge(item));
          entries.append(b);
        }
        if (!visible.length) {
          const empty = key === 'parameter' && !data.materials.length ? '参数待载入'
            : picked ? '本层没有关联项' : lens === 'current' ? '当前工作未引用' : '本层暂无' + lenses[lens] + '项';
          entries.append(el('span', 'ck-empty', empty));
        }
        box.append(entries);
        if (total > 1) box.append(pager('layer-page', index, total, key));
        stack.append(box);
      }
      renderStrip(on);
      if (oldFocus) {
        const restore = [...stack.querySelectorAll('.ck-item')].find((n) => n.dataset.id === oldFocus);
        restore?.focus({ preventScroll: true });
      }
    }

    function renderLibrary() {
      const query = search.value.trim().toLowerCase();
      const matches = data.cards.filter((c) => {
        if (filter.value === 'all' ? c.state === 'retired' : c.state !== filter.value) return false;
        if (!query) return true;
        const values = [c.id, c.code, c.kind, c.title, libraryNames[c.library] + '知识', c.raw.excerpt, c.raw.body,
          c.raw.scope, c.raw.source, ...array(c.raw.tags)];
        return values.some((part) => text(part).toLowerCase().includes(query));
      });
      count.textContent = matches.length;
      const total = Math.ceil(matches.length / pageSize);
      page = clamp(page, 0, Math.max(0, total - 1));
      list.replaceChildren();
      let offset = 0;
      for (const [key, name, sub] of groups) {
        const rows = matches.filter((c) => c.layer === key);
        const start = Math.max(0, page * pageSize - offset);
        const end = Math.min(rows.length, (page + 1) * pageSize - offset);
        offset += rows.length;
        if (end <= start) continue;
        const section = el('section', 'ck-group'), head = el('div', 'ck-group-head'), entries = el('div', 'ck-entries');
        section.dataset.layer = key;
        head.append(el('h4', '', name), el('span', 'ck-num', rows.length), el('span', 'ck-sub', sub));
        for (const c of rows.slice(start, end)) {
          const b = button('card', '', 'ck-entry', c.id);
          b.dataset.state = c.state;
          b.title = caption(c) + ' · ' + c.kind + (c.rev ? ' · R' + c.rev : '');
          b.append(libraryBadge(c), el('span', 'ck-code', c.code), el('span', 'ck-name', c.title), badge(c));
          entries.append(b);
        }
        section.append(head, entries);
        list.append(section);
      }
      if (!matches.length) list.append(el('p', 'ck-empty', query || filter.value !== 'all' ? '没有匹配的知识' : '暂无知识卡'));
      if (total > 1) list.append(pager('page', page, total));
    }

    function renderRelations(section, key) {
      const refs = data[key].get(focusId);
      const links = el('div', 'ck-rel-links');
      // Reserve the preceding page's space so a short last page cannot
      // lower the scroll limit or move the pager out from under the pointer.
      const previous = section.querySelector('.ck-rel-links');
      if (previous) links.style.minHeight = previous.getBoundingClientRect().height + 'px';
      const total = Math.ceil(refs.size / 12), index = Math.min(relationPages.get(key) || 0, total - 1);
      const name = key === 'incoming' ? '上游依据' : '下游影响与产出';
      for (const id of [...refs.keys()].slice(index * 12, (index + 1) * 12)) {
        const n = data.nodes.get(id);
        const b = button('focus', n.code, '', id);
        if (n.library) b.prepend(libraryBadge(n));
        b.title = caption(n);
        b.setAttribute('aria-label', '聚焦' + (n.library ? libraryNames[n.library] + '知识 ' : '') + caption(n));
        links.append(b);
      }
      section.replaceChildren(el('h4', '', name + ' · ' + refs.size), links);
      if (total > 1) section.append(pager('relation-page', index, total, key));
    }

    function renderInspector() {
      disclosures.clear();
      details.replaceChildren();
      const item = data.nodes.get(focusId);
      if (!item) {
        details.append(el('p', 'ck-empty', '选择节点查看详细信息'));
        return;
      }
      const meta = el('div', 'ck-meta');
      if (item.library) meta.append(libraryBadge(item));
      meta.append(el('span', '', item.kind + (item.rev ? ' · R' + item.rev : '')), badge(item));
      details.append(meta);
      expandable(details, [el('h3', '', caption(item))], '展开标题');
      const full = text(item.raw?.body), summary = item.summary || full;
      if (summary && (summary !== item.title || (full && full !== summary))) {
        expandable(details, [el('p', '', summary)], '展开全文', full);
      }
      if (data.affected.has(item.id)) {
        const warning = el('p', 'ck-warning', item.reason || '这条路径上有依据需要复查，请核对引用版本。');
        expandable(details, [warning], '展开失效原因');
      }
      for (const key of ['incoming', 'outgoing']) {
        if (!data[key].get(item.id)?.size) continue;
        const section = el('section', 'ck-relations');
        renderRelations(section, key);
        details.append(section);
      }
      details.append(actions(item));
      measureDisclosures();
    }

    function drawMap(animate = false) {
      if (!destroyed && view === 'evolution') {
        branchKeys = graph.draw(data, focusId, folded, has('onInspect'), animate);
      }
    }
    function render(animate = false, libraryChanged = false) {
      controls();
      if (view === 'layers') {
        graph.pause();
        renderLayers();
        if (libraryChanged || !list.childElementCount) renderLibrary();
      } else {
        if (libraryChanged) list?.replaceChildren();
        renderInspector();
        drawMap(animate);
      }
    }

    function initialFocus(mode) {
      const first = data.cards.find((item) => item.state === mode);
      if (mode === 'draft' && first) return first.materialId || first.runId || first.id;
      if (mode === 'stale' && first) {
        const downstream = data.outgoing.get(first.id);
        const related = downstream && [...downstream.keys()].find((id) => data.nodes.get(id).type === 'run');
        return related || first.id;
      }
      return data.run?.id || data.nodes.keys().next().value || '';
    }
    function navigate(id, remember = true) {
      if (!data.nodes.has(id) || id === focusId) return;
      if (remember && focusId && data.nodes.has(focusId)) {
        history.push({ id: focusId, lens, folded: new Set(folded), camera: graph.camera() });
        if (history.length > 80) history.shift();
      }
      focusId = id;
      folded.clear();
      relationPages.clear();
      details.scrollTop = 0;
      graph.reset();
    }
    function restore(index) {
      const entry = history[index];
      if (!entry) return;
      history.length = index;
      focusId = entry.id;
      lens = entry.lens;
      folded = entry.folded;
      graph.move(entry.camera);
      relationPages.clear();
      details.scrollTop = 0;
      render(true);
    }
    function setView(key) {
      if (destroyed || !['layers', 'evolution'].includes(key)) return;
      view = pmic ? 'evolution' : key;
      render();
    }
    function setLens(key) {
      if (destroyed || !Object.hasOwn(lenses, key)) return;
      navigate(initialFocus(key), view === 'evolution');
      lens = key;
      picked = pending = '';
      folded.clear();
      layerPages.clear();
      graph.reset();
      if (body) body.scrollTop = 0;
      render(true);
    }
    function focus(key) {
      if (destroyed) return;
      const id = idOf(key), item = data.items.get(id);
      pending = '';
      if (view === 'layers' && item) {
        picked = id;
        layerPages.clear();
        render();
      } else if (view === 'layers' && data.nodes.get(id)?.type === 'run') {
        update({ focusRunId: id, lens: 'current' });
      } else if (data.nodes.has(id)) {
        view = 'evolution';
        navigate(id);
        render(true);
      } else if (id && !data.cards.some((c) => c.id === id && c.state === 'retired')) {
        // onInspect can return before the shell has finished loading material details.
        pending = id;
      }
    }
    function update(next = {}) {
      if (destroyed) return;
      const patch = next && typeof next === 'object' ? next : {};
      const oldProject = opts.project?.id, oldRun = data?.run?.id;
      opts = { ...opts, ...patch };
      data = indexData(opts);
      const projectChanged = oldProject !== opts.project?.id;
      const changed = projectChanged || oldRun !== data.run?.id;
      if (projectChanged) {
        if (body) {
          filter.value = 'all';
          search.value = '';
        }
        pending = '';
        page = 0;
      }
      if (!pmic && ['layers', 'evolution'].includes(patch.view)) view = patch.view;
      const changeLens = Object.hasOwn(lenses, patch.lens) && patch.lens !== lens;
      if (changeLens) lens = patch.lens;
      if (changed || changeLens || (picked && !data.items.has(picked))) {
        picked = '';
        layerPages.clear();
      }
      if (changed || changeLens || !data.nodes.has(focusId)) {
        focusId = initialFocus(lens);
        history.length = 0;
        folded.clear();
        relationPages.clear();
        graph.reset();
      } else {
        for (let i = history.length - 1; i >= 0; i--) {
          if (!data.nodes.has(history[i].id)) history.splice(i, 1);
        }
      }
      render(false, true);
      if (pending && (data.items.has(pending) || data.nodes.has(pending))) focus(pending);
    }

    function activate(b, event) {
      const d = b.dataset, id = d.id;
      if (d.ckView) return setView(d.ckView);
      if (d.ckLens) return setLens(d.ckLens);
      if (b.classList.contains('ck-branch')) {
        if (folded.has(d.branch)) folded.delete(d.branch);
        else folded.add(d.branch);
        drawMap(true);
        return;
      }
      switch (d.ck) {
        case 'expand': toggleDisclosure(b); break;
        case 'close':
          if (has('onClose')) {
            event?.stopPropagation();
            invoke('onClose');
          } else destroy();
          break;
        case 'clear':
        case 'pick':
          picked = d.ck === 'clear' || picked === id ? '' : id;
          pending = '';
          layerPages.clear();
          render();
          break;
        case 'card':
          if (has('onCard')) invoke('onCard', id);
          else if (data.items.has(id)) focus(id);
          break;
        case 'verify':
          if (data.items.get(id)?.state === 'draft') invoke('onVerify', id);
          break;
        case 'absorb':
          if (canAbsorb(data.items.get(id))) invoke('onAbsorb', id);
          break;
        case 'promote':
          if (data.items.get(id)?.library === 'personal') invoke('onPromote', id);
          break;
        case 'run':
          invoke('onRun', id);
          break;
        case 'inspect':
          invoke('onInspect', id, d.name ? { name: d.name } : null);
          break;
        case 'trace':
          view = 'evolution';
          focus(id);
          break;
        case 'focus':
          if (id === focusId) graph.reset();
          else focus(id);
          break;
        case 'back': restore(history.length - 1); break;
        case 'crumb': restore(Number(id)); break;
        case 'fold':
          folded = folded.size ? new Set() : new Set(branchKeys);
          drawMap(true);
          break;
        case 'reset': graph.reset(); break;
        case 'plus': graph.zoom(1.2); break;
        case 'minus': graph.zoom(1 / 1.2); break;
        case 'layer-page':
          layerPages.set(d.group, Number(id));
          renderLayers();
          break;
        case 'relation-page': {
          const section = b.closest('.ck-relations'), top = details.scrollTop;
          const restore = b === document.activeElement, direction = b.matches(':first-child') ? 0 : 1;
          relationPages.set(d.group, Number(id));
          renderRelations(section, d.group);
          if (restore) {
            const buttons = section.querySelectorAll('.ck-pager button');
            const next = buttons[direction].disabled ? buttons[1 - direction] : buttons[direction];
            next.focus({ preventScroll: true });
          }
          details.scrollTop = top;
          break;
        }
        case 'pending':
          filter.value = lens;
          search.value = '';
          page = Math.floor(data.cards.filter((c) => c.state === lens && c.layer !== 'pending').length / pageSize);
          renderLibrary();
          list.querySelector('[data-layer=pending]')?.scrollIntoView({ block: 'nearest' });
          break;
        case 'page':
          page = Number(id);
          renderLibrary();
          libraryHead.scrollIntoView({ block: 'nearest' });
          break;
      }
    }
    listen(root, 'click', (event) => {
      const b = event.target.closest('button,[data-ck],.ck-branch');
      if (b && root.contains(b)) activate(b, event);
    });
    if (body) {
      listen(tabs, 'keydown', (event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const first = event.key === 'Home' || (event.key !== 'End' && view !== 'layers');
        setView(first ? 'layers' : 'evolution');
        tabs.children[first ? 0 : 1].focus();
      });
      function queryChanged() {
        page = 0;
        renderLibrary();
      }
      listen(search, 'input', queryChanged);
      listen(filter, 'change', queryChanged);
    }
    function resized() {
      measureDisclosures();
      if (graph.resized()) drawMap();
    }
    let observer;
    function destroy() {
      if (destroyed) return;
      destroyed = true;
      graph.pause();
      observer?.disconnect();
      disclosures.clear();
      for (const remove of listeners) remove();
      listeners.length = 0;
      mounts.delete(host);
      root.remove();
    }
    const api = { update, setView, setLens, focus, destroy };
    try {
      listen(window, 'aw-themechange', () => drawMap());
      listen(window, 'blur', graph.cancelGesture);
      if (window.ResizeObserver) {
        observer = new ResizeObserver(resized);
        observer.observe(graph.stage);
        observer.observe(root);
      } else listen(window, 'resize', resized);
      mounts.set(host, api);
      update(initial);
      return api;
    } catch (err) {
      destroy();
      throw err;
    }
  }

  window.CoreKnowledge = { open };
})();
