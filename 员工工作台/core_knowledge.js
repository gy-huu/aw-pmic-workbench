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

    function parameterLinks() {
      const item = data.nodes.get(focusId), rows = new Map();
      for (const row of data.items.values()) {
        if (row.type !== 'parameter') continue;
        const attached = item.materialId === row.materialId || data.down.get(focusId)?.has(row.id);
        const inRun = item.type === 'run' && (item.id === row.runId || data.incoming.get(focusId)?.has(row.materialId));
        if (attached || inRun) rows.set(row.id, row);
      }
      return rows;
    }

    function renderRelations(section, key) {
      const parameters = key === 'parameters';
      const refs = parameters ? parameterLinks() : data[key].get(focusId);
      if (!refs.size) return;
      const links = el('div', 'ck-rel-links');
      // Reserve the preceding page's space so a short last page cannot
      // lower the scroll limit or move the pager out from under the pointer.
      const previous = section.querySelector('.ck-rel-links');
      if (previous) links.style.minHeight = previous.getBoundingClientRect().height + 'px';
      const total = Math.ceil(refs.size / 12), index = Math.min(relationPages.get(key) || 0, total - 1);
      const name = parameters ? '结构参数与改动' : key === 'incoming' ? '上游依据' : '下游影响与产出';
      for (const id of [...refs.keys()].slice(index * 12, (index + 1) * 12)) {
        if (parameters) {
          const row = refs.get(id);
          const entry = has('onInspect') ? button('inspect', row.title, 'ck-parameter', row.materialId)
            : el('div', 'ck-parameter', row.title);
          entry.dataset.name = row.name;
          entry.append(el('small', '', row.summary));
          links.append(entry);
          continue;
        }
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
      if (pmic) {
        const section = el('section', 'ck-relations');
        renderRelations(section, 'parameters');
        if (section.childElementCount) details.append(section);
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

(() => {
  'use strict';
  if (document.body.dataset.edition !== 'pmic') return;

  window.PmicAssistant = function createPmicAssistant(ctx) {
    const { $, h, api, uid, toast, tell, modal, close, project, state, projectReadOnly } = ctx;
    const onOpenCard = ctx.onOpenCard || ctx.openCard;
    const pmicModelText = ctx.pmicModelText || ((value) => String(value || ''));
    const keys = { pin: 'aw.pmic.assist.pin.v1', seen: 'aw.pmic.assist.seen.v1', scope: 'aw.pmic.assist.scope.v1' };
    function load(key) {
      try { return localStorage.getItem(keys[key]); } catch { return null; }
    }
    function save(key, value) {
      try { localStorage.setItem(keys[key], value); } catch { /* Session-only preferences. */ }
    }
    const seen = new Map();
    try {
      for (const [key, stamp] of Object.entries(JSON.parse(load('seen') || '{}'))) seen.set(key, stamp);
    } catch { /* Ignore a corrupt local preference. */ }
    const presets = [
      ['circuit', '电路优化专项', '电路设计与独立复核 · 专项报告 · 不自动建卡'],
      ['layout', '版图寄生专项', '走线、过孔与匹配复核 · 专项报告 · 不自动建卡'],
      ['waveform', '波形诊断专项', '尖峰、跌落与振荡归因 · 专项报告 · 不自动建卡'],
      ['shell_only', '仅建轻量项目壳', '仅绑定工程库，不派工。可进入图纸审阅或芯助对话'],
    ];
    const paths = {
      folder: 'M3 6h7l2 2h9v12H3zM3 11h18',
      pin: 'm14 3 7 7-4 1-4 4v4l-8-8h4l4-4zM9 15l-6 6',
      open: 'M14 4h6v6M20 4 9 15M10 5H4v15h15v-6',
      close: 'm6 6 12 12M18 6 6 18',
      cards: 'M7 4h14v12H7zM3 8v12h14M10 8h8m-8 4h5',
      chat: 'M4 4h16v13H9l-5 4zM8 9h8m-8 4h5',
      dispatch: 'M3 10 21 3l-7 18-3-8zM11 13 21 3',
      note: 'M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h4',
      settings: 'M4 7h4m4 0h8M4 17h8m4 0h4M8 5h4v4H8zM12 15h4v4h-4z',
    };
    const icon = (name) => `<svg class="pa-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
    const chip = `<svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="1.8"
      stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
      <rect x="6" y="6" width="20" height="20" rx="4"/>
      <path d="M11 3v3m5-3v3m5-3v3M11 26v3m5-3v3m5-3v3M3 11h3m-3 5h3m-3 5h3M26 11h3m-3 5h3m-3 5h3M9 18h4v-6h6v6h4"/></svg>`;
    const root = document.createElement('div');
    root.id = 'pmicAssistRoot';
    root.innerHTML = `
      <button id="pmicAssistFab" type="button" aria-label="打开芯助随身总控 (Alt+A)" title="芯助 · 随身进度与局部优化 (Alt+A)"
        aria-controls="pmicAssistPanel" aria-expanded="false">${chip}芯助<span id="pmicAssistBadge" hidden></span></button>
      <section id="pmicAssistPanel" aria-label="芯助随身总控" hidden>
        <div class="pa-head">
          <div class="pa-brand">${chip}<strong>芯助</strong><span class="pa-status" role="status"></span></div>
          <div class="pa-actions">
            <button type="button" data-pa="openCutIn" aria-label="已有项目切入与接手 / Cadence 工程库绑定" title="已有项目切入与接手 / Cadence 工程库绑定">${icon('folder')}</button>
            <button type="button" data-pa="togglePin" aria-pressed="false" aria-label="钉住常驻（切换工作区不自动收起）" title="钉住常驻（切换工作区不自动收起）">${icon('pin')}</button>
            <button type="button" data-pa="goFlow" aria-label="在 AI 作业全宽画布打开" title="在 AI 作业全宽画布打开">${icon('open')}</button>
            <button type="button" data-pa="close" aria-label="收起芯助悬浮窗">${icon('close')}</button>
          </div>
        </div>
        <div class="pa-tabs">
          <button type="button" data-pa-tab="progress" aria-pressed="true">进度 <span class="pa-count" hidden></span></button>
          <button type="button" data-pa-tab="chat" aria-pressed="false">对话</button>
          <select id="pmicAssistScope" aria-label="进度项目范围"><option value="current">当前项目</option><option value="all">全部项目</option></select>
          <label class="pa-chat-scope" hidden><input id="pmicAssistChatScope" type="checkbox">跨项目进度上下文</label>
        </div>
        <div class="pa-feed" data-view="progress"></div>
        <div class="pa-feed" data-view="chat" hidden></div>
        <div class="pa-composer">
          <div class="pa-picker" id="pmicAssistRefs" hidden></div>
          <div class="pa-binding-change" role="status" hidden></div>
          <div class="pa-notice" role="status" hidden></div>
          <div class="pa-confirm" id="pmicAssistConfirm" hidden>
            <strong role="status"></strong>
            <div class="pa-actions">
              <button type="button" data-pa="confirmDispatch">确认派发</button>
              <button type="button" data-pa="cancelDispatch">取消</button>
            </div>
          </div>
          <textarea id="pmicAssistInput" rows="2" maxlength="4000" aria-label="芯助消息" placeholder="问进度、查现行规格，或直接派发电路/版图局部优化任务…"></textarea>
          <div class="pa-context">
            <button type="button" data-pa="pickRefs" aria-expanded="false" aria-controls="pmicAssistRefs">${icon('cards')} 选依据 <span class="pa-count" hidden></span></button>
            <button type="button" data-pa="openCutIn">${icon('folder')} <span>绑定工程库</span></button>
            <button type="button" data-pa="goTeam" title="打开团队协同" hidden></button>
            <button type="button" data-pa="openModelRouting"></button>
          </div>
          <div class="pa-send">
            <select id="pmicAssistPreset" aria-label="局部专项预设" hidden>
              <option value="auto">自动识别专项</option>${presets.slice(0, 3).map(([k, label]) => `<option value="${k}">${label}</option>`).join('')}
            </select>
            <select id="pmicAssistMode" aria-label="发送模式">
              <option value="chat">和芯助对话</option><option value="dispatch">直派局部专项</option><option value="note">记入随手记草稿</option>
            </select>
            <button type="button" id="pmicAssistSend" data-pa="send" aria-label="提问">${icon('chat')} 提问</button>
          </div>
          <small class="pa-caption"></small>
        </div>
      </section>`;
    document.body.append(root);
    const fab = $('pmicAssistFab'), panel = $('pmicAssistPanel'), input = $('pmicAssistInput');
    const fabTitle = fab.title, fabLabel = fab.getAttribute('aria-label');
    const defaultPrompt = input.placeholder;
    const picker = $('pmicAssistRefs'), scope = $('pmicAssistScope'), mode = $('pmicAssistMode'), preset = $('pmicAssistPreset');
    const chatScope = $('pmicAssistChatScope'), sendButton = $('pmicAssistSend'), confirmBar = $('pmicAssistConfirm');
    const find = (selector) => root.querySelector(selector);
    const progress = find('[data-view="progress"]'), chat = find('[data-view="chat"]');
    const bindingChange = find('.pa-binding-change');
    const pin = find('[data-pa="togglePin"]'), pick = find('[data-pa="pickRefs"]');
    let pinned = load('pin') === '1', currentPage, currentProject, inReview, locked = false, recentOpen = false;
    let pending = null, sending = false, clearing = false, rows = [], messages = [], basis = '', selectionChanged = false;
    let projectVersion = 0, confirmation = null;
    let historyEpoch = 0;
    let navigating = false, parkedCutInDraft = '';
    let lastBinding = '';
    const drafts = new Map();
    // Keep raw paths out of assistantHistory, project drafts and storage.
    const localImports = [];
    // Consent lives only in the active composer, never in a parked project draft.
    const picked = new Map();
    const changedCards = new Set();
    const current = (pid, version) => !locked && pid === project() && version === projectVersion;
    pin.setAttribute('aria-pressed', String(pinned));

    function showPicker(show) {
      if (show && readOnlyTeam()) return;
      picker.hidden = !show;
      pick.setAttribute('aria-expanded', String(show));
      if (show) updateRefs(state());
    }
    function toggle(show = panel.hidden) {
      if (locked) return;
      panel.hidden = !show;
      fab.setAttribute('aria-expanded', String(show));
      if (show) {
        sync(state());
        input.focus({ preventScroll: true });
      } else {
        showPicker(false);
        cancelDispatch();
        chatScope.checked = false;
      }
    }
    function selectTab(tab) {
      for (const b of root.querySelectorAll('[data-pa-tab]')) b.setAttribute('aria-pressed', String(b.dataset.paTab === tab));
      progress.hidden = tab !== 'progress';
      chat.hidden = tab !== 'chat';
      if (chat.hidden) chatScope.checked = false;
      scope.hidden = progress.hidden;
      showPicker(false);
      sync(state());
      if (!chat.hidden) chat.scrollTop = chat.scrollHeight;
    }
    const events = new AbortController();
    const narrow = matchMedia('(max-width: 970px)');
    function syncFabPlacement() {
      if (window.innerWidth <= 970 || document.body.classList.contains('pmic-review-wide')) {
        const routing = document.querySelector('.core-bar .links #routing');
        if (routing && fab.nextElementSibling !== routing) routing.before(fab);
      } else if (fab.parentElement !== root) root.prepend(fab);
    }
    syncFabPlacement();
    narrow.addEventListener('change', syncFabPlacement, { signal: events.signal });
    window.addEventListener('resize', syncFabPlacement, { signal: events.signal });
    const placementObserver = new MutationObserver(syncFabPlacement);
    placementObserver.observe(document.body, { attributeFilter: ['class'] });
    document.addEventListener('click', (event) => {
      if (!pinned && !panel.hidden && !root.contains(event.target) && !fab.contains(event.target) && !$('panel').open) toggle(false);
    }, { capture: true, signal: events.signal });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !event.isComposing && !pinned && !panel.hidden && !root.inert &&
          !$('panel')?.open && !document.body.classList.contains('drawer-open') &&
          !(narrow.matches && document.body.classList.contains('sideOpen'))) {
        event.preventDefault();
        toggle(false);
        fab.focus({ preventScroll: true });
      }
    }, { capture: true, signal: events.signal });
    fab.onclick = () => toggle();
    scope.onchange = () => {
      save('scope', scope.value);
      sync(state());
      progress.scrollTop = 0;
    };

    function setText(el, text) {
      if (el.textContent !== text) el.textContent = text;
    }
    function count(el, n) {
      el.hidden = !n;
      setText(el, n ? String(n) : '');
    }
    // Patch the scrollable sections independently. The composer and its selections stay mounted.
    const previous = new WeakMap();
    function update(el, html, follow = false) {
      if (previous.get(el) === html) return;
      const top = el.scrollTop, end = el.scrollHeight - el.clientHeight - top < 32;
      el.innerHTML = html;
      previous.set(el, html);
      el.scrollTop = follow && end ? el.scrollHeight : top;
    }
    const live = (r) => ['running', 'waiting', 'queued'].includes(r.state);
    const finished = (r) => ['done', 'approved', 'review', 'completed', 'delivered', 'succeeded'].includes(r.state);
    const keyOf = (r) => `${r.projectId}/${r.runId}`;
    // Keep question text out of localStorage. A step can ask again in the same timestamp.
    const lastQuestion = new Map();
    const stamp = (r) => [r.hasAsking ? 'asking' : r.state, r.stepId, r.updatedAt].join('|');
    const persistSeen = () => save('seen', JSON.stringify(Object.fromEntries([...seen].slice(-1000))));
    function unread(r) {
      return (r.hasAsking || finished(r)) && seen.get(keyOf(r)) !== stamp(r);
    }
    function markRead(items) {
      for (const r of items.filter(unread)) {
        seen.delete(keyOf(r));
        seen.set(keyOf(r), stamp(r));
      }
      persistSeen();
      sync(state());
    }
    function projectRuns(s) {
      const all = new Map();
      for (const r of s.runs || []) {
        const steps = r.steps || [], question = steps.find((v) => v.state === 'asking');
        const active = question || steps.find((v) => v.state === 'running') || steps.at(-1);
        const entry = {
          ...r, runId: r.runId || r.id, projectId: project(), projectName: s.project?.name,
          updatedAt: r.updatedAt || r.updated, stepId: r.stepId || active?.id,
          hasAsking: !!(r.hasAsking || question || r.state === 'asking'),
          pendingQuestion: r.pendingQuestion || question?.pendingChoice?.question,
          activeWorkerName: r.activeWorkerName || s.roles?.find((role) => role.id === active?.worker)?.name || active?.worker,
          activeModel: r.activeModel || active?.modelLabel,
        };
        all.set(keyOf(entry), entry);
      }
      for (const r of s.crossProjectRuns || []) {
        const key = keyOf(r), local = all.get(key);
        all.set(key, local ? {
          ...local, ...r, nextStep: r.nextStep || local.nextStep, pendingQuestion: local.pendingQuestion || r.pendingQuestion,
          activeWorkerName: r.activeWorkerName || local.activeWorkerName, activeModel: r.activeModel || local.activeModel,
        } : r);
      }
      for (const [key, r] of all) {
        if (r.hasAsking) {
          if (lastQuestion.has(key) && lastQuestion.get(key) !== r.pendingQuestion && seen.delete(key)) persistSeen();
          lastQuestion.set(key, r.pendingQuestion);
        } else lastQuestion.delete(key);
      }
      return [...all.values()].sort((a, b) => String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')));
    }
    function runCard(r, recent = false) {
      const index = rows.indexOf(r);
      const label = r.hasAsking ? '待拍板' : ({
        running: '运行中', queued: '排队中', waiting: '等待中', stopped: '已停止', failed: '未完成',
        blocked: '受阻', stale: '依据已更新', approved: '已接收', review: recent ? '待判断' : '已回复',
      })[r.state] || (finished(r) ? '已回复' : r.state);
      const meta = [r.activeWorkerName || r.activeWorker, pmicModelText(r.activeModel), label, recent && ctx.smallDate(r.updatedAt)]
        .filter(Boolean).map((text) => `<span>${h(text)}</span>`).join(' · ');
      const brief = r.pendingQuestion || r.conclusionBrief || r.nextStep;
      return `<article class="pa-item"><button type="button" class="pa-run" data-pa="openRun" data-row="${index}" data-run-id="${h(r.runId)}">
        <span class="pa-meta">${scope.value === 'all' ? `<span class="pa-project">${h(r.projectName || r.projectId)}</span> ` : ''}
        ${!r.hasAsking && live(r) ? '<i class="pa-live"></i> ' : ''}${meta}</span>
        <strong>${h(r.milestoneTitle || r.task || '专项分析')}</strong>${brief ? `<span class="pa-brief">${h(brief)}</span>` : ''}
        </button>${recent && (r.projectId !== project() || !readOnlyTeam()) ? `<button type="button" class="pa-continue" data-pa="continue" data-row="${index}">继续局部优化</button>` : ''}</article>`;
    }
    function teamItems(room) {
      if (!room?.enabled || projectReadOnly()) return [];
      const members = room.members || [], me = members.find((m) => m.memberId === room.memberId);
      if (room.readOnly || !('me' in room ? room.me : me)) return [];
      const mine = me?.domains || [];
      // A reassigned domain follows its current holder. Only vacant domains fall back to the host.
      const author = (domain) => mine.includes(domain) ||
        (room.isHost && !members.some((m) => m.domains?.includes(domain)));
      const items = [];
      for (const d of room.demands || []) {
        const incoming = d.state === 'open' && mine.includes(d.toDomain);
        const followUp = ['delivered', 'clarify'].includes(d.state) && author(d.fromDomain);
        if (incoming || followUp)
          items.push(['demand', d.id, incoming ? '待我接单' : d.state === 'delivered' ? '待我回验' : '待我补充', d.title || d.code || '协同需求']);
      }
      for (const p of room.cardProposals || []) {
        const detail = p.state === 'needs_detail' && (p.fromMemberId === room.memberId || author(p.fromDomain));
        if (detail || (p.state === 'pending' && (room.isHost || mine.includes('architecture'))))
          items.push(['proposal', p.id, detail ? '补充提案' : '审核提案', p.card?.title || p.targetCode || '项目知识提案']);
      }
      for (const t of room.takeovers || []) {
        if (t.state === 'pending' && mine.includes(t.domain))
          items.push(['takeover', t.id, '接手申请', `${t.fromName || '同事'} 申请接手${room.domains?.[t.domain] || t.domain}`]);
      }
      return items;
    }
    function renderProgress(s) {
      const all = projectRuns(s);
      rows = scope.value === 'all' ? all : all.filter((r) => r.projectId === project());
      const team = teamItems(s.collab);
      const decisions = rows.filter((r) => r.hasAsking), deliveries = rows.filter((r) => !r.hasAsking && unread(r));
      const active = rows.filter((r) => live(r) && !r.hasAsking);
      const counts = [
        decisions.length && `待拍板 ${decisions.length} 项`,
        deliveries.length && `未读交付 ${deliveries.length} 份`,
        team.length && `协同 ${team.length} 项`,
      ].filter(Boolean).join(' · ');
      const n = rows.filter(unread).length, status = find('.pa-status');
      fab.dataset.running = all.some((r) => r.state === 'running') ? '1' : '0';
      status.dataset.running = active.length ? '1' : '0';
      setText(status, counts || (active.length ? `${active.length} 轮作业执行中` : '空闲就绪'));
      const badgeHint = n + team.length > 0
        ? ` · 未读交付与待拍板 ${n} 项${team.length ? ` · 协同 ${team.length} 项` : ''}` : '';
      fab.title = fabTitle + badgeHint;
      fab.setAttribute('aria-label', fabLabel + badgeHint);
      count($('pmicAssistBadge'), n + team.length);
      count(find('.pa-tabs .pa-count'), n + team.length);
      if (panel.hidden || progress.hidden) return;
      const recent = rows.filter((r) => !r.hasAsking && !live(r) && !unread(r)).slice(0, 6);
      let html = '';
      for (const [tone, title, items] of [['amber', '待你拍板', decisions], ['mint', '新交付', deliveries], ['cyan', '执行中', active]]) {
        if (!items.length) continue;
        const read = !html && n ? '<button type="button" data-pa="markAllRead">全部已读</button>' : '';
        html += `<section class="pa-group" data-tone="${tone}"><div class="pa-section"><strong>${title}</strong>
          <span>${items.length}</span>${read}</div>${items.map((r) => runCard(r)).join('')}</section>`;
      }
      if (recent.length) html += `<details><summary>最近记录 · ${recent.length}</summary>${recent.map((r) => runCard(r, true)).join('')}</details>`;
      if (team.length) html = `<section class="pa-group pa-team" data-tone="cyan">
        <div class="pa-section"><strong>团队协同待办</strong><span>${team.length}</span></div>
        ${team.map(([kind, id, label, title]) => `<button type="button" data-pa="teamItem" data-kind="${kind}" data-id="${h(id)}">
          <span class="pa-project">${label}</span><strong class="pa-brief">${h(title)}</strong>${icon('open')}</button>`).join('')}
        </section>` + html;
      update(progress, html || `<div class="pa-empty"><strong>暂无作业记录</strong><p>可以从已有电路或版图开始，随时在这里查看交付进度。</p>
        <button type="button" data-pa="openCutIn">${icon('folder')} 已有项目切入与接手（直连 Cadence 库）</button></div>`);
      const recentList = progress.querySelector('details');
      if (recentList) {
        recentList.open = recentOpen;
        recentList.ontoggle = () => { if (recentList.isConnected) recentOpen = recentList.open; };
      }
    }

    const statusPrompt = '查看当前进度与待拍板';
    const readOnlyTeam = () => state().collab?.enabled && projectReadOnly();
    const readOnlyTip = '当前为已退出的团队只读副本，支持本机进度直查；如需重新配对可先结项归档此副本';
    // Only allow unambiguous local lookups. Mixed questions such as “分析当前进度” use the model.
    function localLookup(message) {
      const subject = /进度|进行中|跑完|待办|待拍板|新回复|状态|在跑什么|在做什么|正在跑|待回答|待回复|待确认|待处理|有哪些作业|完成了|规格|硬边界|硬约束|红线|指标|绑定|库路径|工程路径|cds\.lib/gi;
      return subject.test(message) && !message.replace(subject, '')
        .replace(/请|帮我|看|查|询|显示|列出|一下|现在|当前|现行|本|项目|工程|作业|任务|有|哪些|是什么|如何|怎么样|了吗|吗|的|和|与|、|[，,。?？\s]/g, '');
    }
    const importIntent = /导入|归纳|识别|整理|提炼|吸收|入库|知识库|技能|skill/i;
    const filesystemRoot = /^\/(?:ic|proj|projects|home|Users|mnt|data|opt|srv|workspace|share|eda)\//;
    function externalPath(message) {
      // Net names also start with '/'. Ignore waveform operands even under a known root,
      // but continue looking for a real path elsewhere in the same question.
      const starts = /(?<![\w./\\])(?:file:\/\/\/|[a-z]:[\\/](?!\/)|~\/|\\\\(?=[^\\/\s]+\\[^\\/\s])|\/(?!\/))/gi;
      let start = -1;
      for (const { index } of message.matchAll(starts)) {
        if (message[index] === '/' && (!filesystemRoot.test(message.slice(index)) ||
            /\b[vi](?:t|f|dc|ac)?\s*\(\s*["']?\s*$/i.test(message.slice(0, index)))) continue;
        start = index;
        break;
      }
      if (start < 0) return '';
      const tail = message.slice(start);
      const quote = { '"': '"', "'": "'", '“': '”', '‘': '’', '「': '」', '『': '』', '`': '`',
        '（': '）', '(': ')', '[': ']', '【': '】', '《': '》' }[message[start - 1]];
      const token = quote && tail.includes(quote) ? tail.slice(0, tail.indexOf(quote)).trim()
        : tail.split(/[\s"'“”‘’`<>，。；、！？：,;!?「」『』【】]/, 1)[0]
          .replace(/(?<![\\/])(?:里的资料|中的内容|的内容|并)?(?:导入|归纳|识别|整理|提炼|吸收|入库)[^./\\]*$/, '')
          .replace(/\.+$/, '');
      if (!/^file:\/\/\//i.test(token)) return token;
      const path = token.slice('file://'.length).replace(/^\/(?=[a-z]:\/)/i, '');
      try { return decodeURI(path); } catch { return path; }
    }
    function openImport(path) {
      return (ctx.openExternalLibrary || window.__awOpenExternalLibrary)?.(path ? { initialPath: path, autoAi: true } : {});
    }
    function formatted(text) {
      // Keep engineering notation, lists and paragraphs verbatim. Never interpret pasted markup.
      return h(text).replace(/```[^\n`]*\n([\s\S]*?)```|`([^`\n]+)`|\*\*([^*\n]+)\*\*/g,
        (_, block, inline, bold) => block != null ? `<pre><code>${block}</code></pre>` :
          inline != null ? `<code>${inline}</code>` : `<strong>${bold}</strong>`);
    }
    function bubble(reply, index) {
      if (reply.role === 'user')
        return `<article class="pa-message" data-role="user"><div class="pa-text">${h(reply.text)}</div></article>`;
      const local = reply.source === 'local';
      const refs = (reply.refs || []).map((ref, i) => ['card', 'run'].includes(ref.kind) ?
        `<button type="button" data-pa="reference" data-ref="${i}">${h([ref.code, ref.title].filter(Boolean).join(' · ') || ref.id)}</button>` : '').join('');
      const actions = local && reply.initialPath
        ? `<div class="pa-refs"><button type="button" data-pa="openExternalLib" data-path="${h(reply.initialPath)}">📁 重新打开归纳面板</button></div>`
        : !local && reply.text && project() && !projectReadOnly()
        ? `<div class="pa-actions"><button type="button" data-pa="saveReplyCard">＋ 存为待核经验卡</button>
           <button type="button" data-pa="promoteReplyTask">${icon('open')} 转正式专项任务</button></div>` : '';
      return `<article class="pa-message" data-role="assistant" data-message="${index}">
        <span class="pa-engine">${h(local ? '本机直查' : reply.engine || (reply.source === 'fallback' ? '本机备用回答' : '绑定模型'))}</span>
        <div class="pa-text">${formatted(reply.text)}</div>${refs ? `<div class="pa-refs">${refs}</div>` : ''}${actions}</article>`;
    }
    const lastUser = (history) => history.findLast((m) => m.role === 'user');
    const turnKey = (m) => JSON.stringify([m?.id, m?.at, m?.timestamp, m?.text]);
    function renderChat(history) {
      messages = history || [];
      // A poll can receive the persisted pair before askAssistant resolves. The
      // window stays at 24 entries, and consecutive questions may be identical.
      if (pending?.pid === project()) {
        const tail = lastUser(messages);
        if (tail?.text === pending.message && (messages.length > pending.before || turnKey(tail) !== pending.lastTailKey))
          pending = null;
      }
      if (panel.hidden || chat.hidden) return;
      const waiting = pending?.pid === project();
      if (!messages.length && !localImports.length && !waiting) {
        const actions = project()
          ? `<button type="button" data-pa="prompt">${statusPrompt}</button>
            ${readOnlyTeam() || state().architectures?.length ? '' : '<button type="button" data-pa="openSignalFlow">🔀 快速生成模块信号流图</button>'}`
          : '<button type="button" data-pa="openCutIn">⚡ 已有项目切入与接手</button>';
        return update(chat, `<div class="pa-empty"><strong>想先核对哪项设计？</strong>
          <p>${readOnlyTeam() ? '可在本机查询项目进度、待办与现行规格。' : '可以查项目依据，也可以带上图纸和工况讨论局部优化。'}</p>
          ${actions}<button type="button" data-pa="openExternalLib">📁 外部资料 AI 归纳知识与 Skill</button></div>`);
      }
      const turns = messages.map(bubble);
      // Anchor the view-only exchanges to the preceding saved turn across polls and replies.
      for (let i = localImports.length - 1; i >= 0; i--) {
        const { after, offset, message, initialPath } = localImports[i];
        const position = after ? messages.findIndex((m) => m.id === after) + 1 : offset;
        turns.splice(position, 0, bubble({ role: 'user', text: message }), bubble({
          role: 'assistant', source: 'local', initialPath,
          text: '已定位外部路径，正在打开「外部内容 AI 识别与归纳」面板。请先核对本地摘录，再点击「✨ 用 AI 自动识别并归纳」，生成待核知识卡与 Skill 技能。',
        }, -1));
      }
      let html = turns.length ? `<div class="pa-section"><strong>随身对话</strong>
        <button type="button" data-pa="clearAssistant" ${sending ? 'disabled' : ''}>清空对话</button></div>${turns.join('')}` : '';
      if (waiting) {
        html += bubble({ role: 'user', text: pending.message });
        html += '<div role="status"><i class="pa-spinner"></i> 正在核对依据…</div>';
      }
      update(chat, html, true);
    }

    function notice(text = '') {
      const status = find('.pa-notice');
      status.hidden = !text;
      setText(status, text);
    }
    function cancelDispatch() {
      confirmation = null;
      confirmBar.hidden = true;
      sendButton.disabled = sending;
    }
    const personal = (c) => c.library === 'personal' || /^M\d{3,}$/.test(c.code || '');
    const checkSelection = '所选依据已更新，请核对新版并重新勾选后发送。';
    const clearedSelection = '已清空本轮知识卡选择。重试时如需带入，请核对版次并重新勾选。';
    function resetRefs() {
      picked.clear();
      changedCards.clear();
      basis = '';
      selectionChanged = false;
      cancelDispatch();
      notice();
      showPicker(false);
      update(picker, '');
      count(pick.querySelector('.pa-count'), 0);
    }
    const selectableCards = (s) => (s.cards || []).filter((c) => c.state === 'active' && !c.stale &&
      !c.staleReasons?.length && (personal(c) || !c.projectId || c.projectId === project()));
    function selectableDrawings() {
      const { items = [], sandboxes = [] } = ctx.reviews();
      return [
        ...items.filter((d) => d.state !== 'approved' || d.isCurrent).map((d) => [ctx.referenceKey(d), d]),
        ...sandboxes.map((d) => [ctx.sandboxKey(d), d]),
      ];
    }
    function updateRefs(s) {
      if (picker.hidden && !basis && !picked.size) return;
      const cards = selectableCards(s), drawings = selectableDrawings();
      // A revised personal card needs fresh consent even if its id is unchanged.
      for (const [id, rev] of picked) {
        if (!cards.some((c) => c.id === id && Number(c.rev) === rev)) {
          picked.delete(id);
          changedCards.add(id);
          selectionChanged = true;
        }
      }
      if (basis && !drawings.some(([key]) => key === basis)) {
        basis = '';
        selectionChanged = true;
      }
      if (selectionChanged) {
        cancelDispatch();
        notice(checkSelection);
      }
      count(pick.querySelector('.pa-count'), picked.size + Number(!!basis));
      if (picker.hidden) return;
      const options = cards.map((c) => `<label><input type="checkbox" data-card-id="${h(c.id)}" data-rev="${h(String(c.rev))}">
        <span>${changedCards.has(c.id) ? '<strong class="pa-recheck">请重新核对 · </strong>' : ''}
        ${personal(c) ? '本人 · 手动随包 · ' : ''}${h(c.code)} R${h(c.rev)} · ${h(c.title)}</span></label>`).join('');
      const materials = drawings.map(([key, d]) => `<label><input type="checkbox" data-basis="${h(key)}">
        <span>${h(d.id)} · ${h(d.subject || d.title)} r${h(d.rev)}</span></label>`).join('');
      update(picker, options || materials ? `<small>手动随包仅限本次发送，所选依据将提供给绑定模型。</small>${options}
        ${materials ? `<small>图纸或本机沙盒 · 限选一份</small>${materials}` : ''}` : '<small>暂无可选的现行知识、图纸或沙盒稿。</small>');
      for (const box of picker.querySelectorAll('input'))
        box.checked = box.dataset.cardId ? picked.has(box.dataset.cardId) : box.dataset.basis === basis;
    }
    picker.onchange = ({ target }) => {
      const { cardId, rev, basis: key } = target.dataset;
      if (cardId) {
        changedCards.delete(cardId);
        target.closest('label').querySelector('.pa-recheck')?.remove();
        if (target.checked) picked.set(cardId, Number(rev));
        else picked.delete(cardId);
      } else if (key) {
        basis = target.checked ? key : '';
        for (const box of picker.querySelectorAll('[data-basis]')) if (box !== target) box.checked = false;
      }
      selectionChanged = false;
      cancelDispatch();
      notice();
      count(pick.querySelector('.pa-count'), picked.size + Number(!!basis));
    };
    const sendModes = {
      chat: ['提问', '进度和规格由本机查询，工程问题交给顾问模型'],
      dispatch: ['派单', '启动后台专项分析，交付报告，不自动建卡'],
      note: ['记草稿', '仅保存到本项目的待核随手记，不调用模型'],
    };
    function updateModelPill(s = state()) {
      const model = find('[data-pa="openModelRouting"]');
      const restricted = Boolean(readOnlyTeam());
      if (restricted) {
        mode.value = 'chat';
        chatScope.checked = false;
        if (confirmation || selectionChanged || picked.size || basis || !picker.hidden || picker.childElementCount) resetRefs();
      }
      if (mode.disabled !== restricted) {
        mode.disabled = restricted;
        input.placeholder = restricted ? '查当前项目进度、待办或现行规格…' : defaultPrompt;
        for (const option of mode.options) {
          if (option.value !== 'chat') option.disabled = option.hidden = restricted;
        }
      }
      pick.hidden = model.disabled = restricted;
      pick.disabled = sending || restricted;
      const advisor = mode.value === 'chat' && pmicModelText(s.assistantModel);
      const route = advisor || pmicModelText(s.model);
      const local = restricted ? '仅本机直查' : mode.value === 'note' && '本机草稿 · 不调模型';
      preset.hidden = mode.value !== 'dispatch';
      chatScope.parentElement.hidden = chat.hidden || mode.value !== 'chat' || restricted;
      const [label, caption] = sendModes[mode.value];
      setText(find('.pa-caption'), restricted ? readOnlyTip : caption);
      if (panel.dataset.mode !== mode.value) {
        panel.dataset.mode = mode.value;
        sendButton.setAttribute('aria-label', label);
        sendButton.innerHTML = `${icon(mode.value)} ${label}`;
      }
      model.title = local || (advisor ? '顾问对话路由：' + advisor : route || '设置模型路由');
      setText(model, local || route || '配置模型');
    }
    input.oninput = () => {
      bindingChange.hidden = true;
      cancelDispatch();
    };
    preset.onchange = cancelDispatch;
    mode.onchange = () => {
      cancelDispatch();
      chatScope.checked = false;
      updateModelPill();
    };
    function dropProject(pid) {
      if (!pid) return;
      drafts.delete(pid);
      if (parkedCutInDraft === pid) parkedCutInDraft = '';
      if (currentProject !== pid) return;
      localImports.length = 0;
      projectVersion++;
      input.value = '';
      mode.value = 'chat';
      preset.value = 'auto';
      pending = null;
      sending = clearing = pick.disabled = chatScope.checked = false;
      resetRefs();
    }
    function sync(s, { page = currentPage, projectId = project(), viewing = inReview } = {}) {
      if (locked) return;
      if (!pinned && !navigating && (page !== currentPage || viewing !== inReview || projectId !== currentProject)) toggle(false);
      if (currentProject !== projectId) {
        localImports.length = 0;
        lastBinding = '';
        bindingChange.hidden = true;
        drafts.set(currentProject || '_global', { text: input.value, mode: mode.value, preset: preset.value });
        const draft = drafts.get(projectId || '_global') || { text: '', mode: 'chat', preset: 'auto' };
        drafts.delete(projectId || '_global');
        input.value = draft.text;
        mode.value = draft.mode;
        preset.value = draft.preset;
        projectVersion++;
        pending = null;
        sending = clearing = pick.disabled = chatScope.checked = false;
        resetRefs();
        scope.value = !projectId || load('scope') === 'all' ? 'all' : 'current';
        scope.options[0].disabled = !projectId;
        currentProject = projectId;
        recentOpen = false;
        progress.scrollTop = chat.scrollTop = 0;
      }
      if (Array.isArray(s.projects)) {
        const active = new Set(s.projects.map((p) => p.id));
        for (const id of drafts.keys()) if (id !== '_global' && !active.has(id)) dropProject(id);
        if (parkedCutInDraft && parkedCutInDraft !== '_global' && !active.has(parkedCutInDraft)) parkedCutInDraft = '';
        if (currentProject && !active.has(currentProject)) dropProject(currentProject);
      }
      if (confirmation && confirmation.route !== dispatchRoute(s)) {
        cancelDispatch();
        notice('模型路由或工程绑定已更新，请重新预览派单。');
      }
      $('panelForm')?.syncCadence?.(s.cadenceEnv);
      currentPage = page;
      inReview = viewing;
      renderProgress(s);
      renderChat(s.assistantHistory);
      updateModelPill(s);
      if (!readOnlyTeam()) updateRefs(s);
      const binding = find('.pa-context [data-pa="openCutIn"]');
      const env = s.projectCadence, path = [env?.lib, env?.cell].filter(Boolean).join('/');
      if (lastBinding !== path) {
        bindingChange.hidden = !projectId || !lastBinding || !path;
        setText(bindingChange, bindingChange.hidden ? '' : `已切换工程绑定至 ${path}`);
        lastBinding = path;
      }
      setText(binding.querySelector('span'), path || '绑定工程库');
      binding.title = path || '绑定 Cadence 工程库';
      const team = find('[data-pa="goTeam"]');
      team.hidden = !s.collab?.enabled;
      if (!team.hidden) setText(team, `团队 · ${s.collab.members?.length || 0} 人`);
    }

    function specialist(text, selected) {
      const choice = selected === 'auto'
        ? /版图|layout|寄生|过孔|匹配|金属|间距/i.test(text) ? 'layout'
          : /波形|瞬态|尖峰|跌落|振铃|psf|vcsv/i.test(text) ? 'waveform' : 'circuit'
        : selected;
      const worker = choice === 'layout' ? 'layout' : 'design';
      const schemes = choice === 'layout' ? [
        ['方案A：宽铜短回路与多排过孔', '缩短大电流回路并增加并联过孔，核算寄生电阻、电感、压降与布线面积。'],
        ['方案B：共心匹配与护环隔离', '采用共心对称布局、屏蔽走线与护环，评估失配、噪声耦合和附加寄生电容。'],
        ['方案C：局部绕线与热流均衡', '保持面积边界，调整热源间距与电流拥挤处的走线，核算电迁移余量与改版量。'],
      ] : choice === 'waveform' ? [
        ['方案A：驱动斜率与死区调整', '对齐开关边沿与尖峰时刻，评估调整驱动斜率及死区对峰值、恢复时间和开关损耗的影响。'],
        ['方案B：寄生振铃与 RC 阻尼', '由振铃周期与衰减包络估算阻尼需求，评估 RC 吸收网络对峰值、恢复时间和额外损耗的影响。'],
        ['方案C：环路补偿与瞬态恢复', '对齐负载阶跃与输出偏差，评估调整补偿零极点对过冲、跌落、恢复时间和相位裕度的影响。'],
      ] : [
        ['方案A：拓扑支路微调与动态增强', '评估增加动态加速或校零支路带来的性能改善、附加功耗与稳定性代价。'],
        ['方案B：Gm/Id 尺寸与工作点重分配', '保持拓扑，调整关键管宽长比与偏置电流，核算最坏 PVT 下的裕量与面积变化。'],
        ['方案C：寄生与失配敏感度优化', '以最少参数改动降低关键节点寄生与器件失配敏感度，量化最坏偏差和剩余风险。'],
      ];
      const subtasks = schemes.map(([title, goal]) => ({ worker, title, goal }));
      return {
        projectId: project(), flow: 'design', deliveryTarget: 'analysis', task: text, accept: '',
        taskTier: 'subblock_opt', researcher: 'feasibility', workers: subtasks.map((s) => s.worker), subtasks,
        include: [], exclude: [], notes: [], tags: [],
      };
    }
    function checkVerdict(steps) {
      const check = steps.findLast((step) => step.phase === 'check');
      const report = check?.history?.findLast((entry) => entry.kind === 'result')?.text;
      const fence = typeof report === 'string' && report.match(/```aw-verdict\b([\s\S]*?)```/i);
      if (!fence) return '';
      let verdict;
      try { verdict = JSON.parse(fence[1]); } catch { return ''; }
      const winner = typeof verdict?.winner === 'string' && verdict.winner.trim();
      const summary = typeof verdict?.summary === 'string' && verdict.summary.trim();
      return [winner && '上轮优选方案　' + winner, summary && '复核摘要　' + summary].filter(Boolean).join('\n');
    }
    function continuationCards(steps) {
      // Fixed project cards are added by the work package. Personal cards need fresh consent.
      const eligible = new Set(selectableCards(state()).filter((c) =>
        c.library !== 'personal' && !String(c.code || '').startsWith('M') && !c.pinned && c.kind !== 'target' &&
        !(c.kind === 'rule' && c.tags?.some((tag) => tag === '规格基线' || tag === '文档导入'))
      ).map((c) => c.id));
      const ids = new Set();
      for (const step of steps) {
        for (const ref of [...(step.coreRefs || []), ...(step.coreDynamicRefs || [])]) {
          const id = ref?.id || ref;
          if (eligible.has(id)) ids.add(id);
          if (ids.size === 32) return [...ids];
        }
      }
      return [...ids];
    }
    function writable() {
      if (!project()) throw Error('请先创建或切入一个项目。');
      if (projectReadOnly()) throw Error('当前项目为只读副本，不能派工或保存草稿。');
    }
    async function capture(text, reply) {
      writable();
      const pid = project(), version = projectVersion;
      await api({
        action: 'capture', projectId: pid, requestId: reply ? (reply._saveRid ||= uid()) : uid(),
        library: 'project', kind: reply ? 'lesson' : 'note',
        state: 'draft', origin: reply ? 'worker' : 'human', shared: false, body: text,
        title: reply ? reply.cardTitle || '芯助局部工程分析摘录' : '',
        scope: reply ? '仅限本项目当前模块与对话所述工况，待工程师核实' : '',
        source: reply ? '芯助随身对话整理（待工程师核实）' : '芯助随手记',
        tags: reply ? ['局部优化'] : ctx.reusableTags(['随手记']), refs: [],
        reason: reply ? '从芯助对话摘录为待核草稿' : '芯助随手记',
      });
      if (!current(pid, version)) return;
      await ctx.refresh(pid, true, true);
      if (current(pid, version)) toast(reply ? '已存为本项目待核经验卡草稿' : '已记入本项目待核随手记');
    }
    const dispatchRoute = (s) => JSON.stringify([s.model, s.modelRouting, s.projectCadence]);
    function disclosure(steps, s) {
      const providerOf = (label) => String(label || '').match(/^(codex|gemini)\b/i)?.[1].toLowerCase();
      const global = providerOf(s.model) || s.modelRouting?.global?.provider?.toLowerCase();
      const channels = new Set();
      let different = false;
      for (const step of steps || []) {
        const resolved = step.resolvedModel || step.model;
        const model = (typeof resolved === 'string' ? resolved : resolved?.model) || (typeof step.model === 'string' ? step.model : '');
        const provider = (resolved?.provider || step.provider || providerOf(step.modelLabel) || providerOf(model) ||
          (/^gpt-/i.test(model) ? 'codex' : '')).toLowerCase();
        if (!provider || provider !== global) different = true;
        const label = ({ codex: 'Codex', gemini: 'Gemini' })[provider] || provider || '渠道未标明';
        const name = model === 'default' ? 'CLI 默认模型' : model || step.modelLabel || '默认模型';
        channels.add(`${label}（${name}）`);
      }
      const n = (s.cards || []).filter((c) => picked.has(c.id) && personal(c)).length;
      if (!channels.size) throw Error('未能确认专项的目标渠道，请重新预览。');
      if (!different && !n) return '';
      return `本次专项将发往：${[...channels].join(' · ')}${n ? ` · 含 ${n} 张本人知识卡` : ''}`;
    }
    async function prepareDispatch(message, include, drawing) {
      const version = projectVersion, selected = preset.value, route = dispatchRoute(state());
      const spec = { ...specialist(message, selected), include, ...(include.length && { includeRevs: Object.fromEntries(picked) }),
        ...(drawing ? { basis: drawing } : {}) };
      spec.budget = ctx.recommendedBudget(spec);
      let preview = await api({ action: 'preview', spec });
      const required = Number(preview.requiredBudget) || Math.max(0, ...(preview.blockers || []).map((b) =>
        Number(String(b).match(/共需(?:至少)?\s*(\d+)\s*字/)?.[1] || 0)));
      if (required > spec.budget && spec.budget < 32000 && projectVersion === version && !locked) {
        spec.budget = Math.min(32000, Math.ceil((required + 1200) / 500) * 500);
        preview = await api({ action: 'preview', spec });
      }
      if (!current(spec.projectId, version) || selectionChanged || route !== dispatchRoute(state()) ||
          message !== input.value.trim() || selected !== preset.value || mode.value !== 'dispatch' || panel.hidden)
        throw Error('派单内容、项目或依据已更新，请核对后再派发。');
      writable();
      const digest = preview.previewDigest || preview.digest;
      if (preview.blockers?.length || preview.enabled === false || !digest || preview.requiredBudget > spec.budget)
        throw Error(preview.blockers?.join('；') || '请在 AI 作业中核对模型与工作包预算后再派发。');
      const plan = { spec, previewDigest: digest, route };
      const text = disclosure(preview.steps, state());
      if (!text) return plan;
      confirmation = plan;
      setText(confirmBar.querySelector('strong'), text);
      confirmBar.hidden = false;
      return null;
    }
    async function send(confirmed = false) {
      if (locked || sending || clearing) return;
      if (readOnlyTeam()) updateModelPill();
      if (confirmed !== !!confirmation) return;
      const original = input.value, message = original.trim(), pid = project(), action = mode.value;
      const version = projectVersion, epoch = historyEpoch;
      if (!message) return input.focus();
      if (action === 'chat') {
        const path = externalPath(message);
        if (path) {
          if (!importIntent.test(message)) return notice('消息包含本机路径。请移除路径后提问，或注明「导入」打开本机预览。');
          localImports.push({ after: messages.at(-1)?.id, offset: messages.length, message, initialPath: path });
          if (localImports.length > 12) localImports.shift(); // Match the 24-turn local conversation window.
          input.value = '';
          chatScope.checked = false;
          resetRefs();
          selectTab('chat');
          return openImport(path);
        }
        if (readOnlyTeam() && !localLookup(message)) return notice('只读副本无法咨询模型。可输入「查看当前进度与待拍板」。');
      }
      if (action === 'dispatch' && !pid) return openCutInModal({ initialNote: original });
      if (action !== 'chat') writable();
      if (action !== 'note') updateRefs(state());
      if (action === 'chat' && picked.size > 24) {
        showPicker(true);
        return tell('对话最多可选 24 张知识卡，请减少选择后发送。');
      }
      if (selectionChanged && action !== 'note') {
        selectionChanged = false;
        showPicker(true);
        return notice(checkSelection);
      }
      const includeCardIds = [...picked.keys()], drawing = basis, approved = confirmation;
      const includeCardRevs = action === 'chat' && includeCardIds.length ? Object.fromEntries(picked) : undefined;
      sending = pick.disabled = true;
      cancelDispatch();
      notice();
      showPicker(false);
      try {
        if (action === 'note') await capture(message);
        else if (action === 'dispatch') {
          const plan = approved || await prepareDispatch(message, includeCardIds, drawing);
          if (!plan) return;
          if (!current(pid, version) || plan.spec.task !== input.value.trim() || plan.route !== dispatchRoute(state()))
            throw Error('派单内容已更新，请核对后重新派发。');
          await api({ action: 'dispatch', spec: plan.spec, previewDigest: plan.previewDigest, requestId: uid() });
        } else {
          pending = { pid, message, before: messages.length, lastTailKey: turnKey(lastUser(messages)) };
          selectTab('chat');
          const res = await api({ action: 'askAssistant', projectId: pid, message, scope: chatScope.checked ? 'all' : 'current',
            includeCardIds, includeCardRevs, basis: drawing });
          if (res.stale === true && current(pid, version)) {
            pending = null;
            // The model may already have received this turn. Do not reuse its consent.
            resetRefs();
            notice('工程绑定或项目上下文刚刚更新，请核对后重新发送。' + (includeCardIds.length ? clearedSelection : ''));
            try { await ctx.refresh(pid, true, true); } catch { /* Keep the stale reply notice. */ }
            return;
          }
          if (current(pid, version) && Array.isArray(res.history)) {
            pending = null;
            historyEpoch++;
            state().assistantHistory = res.history;
            renderChat(res.history);
          }
        }
        if (!current(pid, version)) return;
        if (input.value === original) input.value = '';
        resetRefs();
        if (action === 'dispatch') selectTab('progress');
        if (action !== 'note') await ctx.refresh(pid, true, true);
        if (current(pid, version) && action === 'dispatch') toast('已派发局部专项分析任务，后台执行中');
      } catch (e) {
        if (!current(pid, version)) return;
        pending = null;
        // Consume the whole turn before refresh. A conflict on M001 must not
        // leave an unchanged M002 authorized for the next request.
        resetRefs();
        if (action === 'note' && !includeCardIds.length) throw e;
        try { await ctx.refresh(pid, true, true); } catch { /* Preserve the original request error. */ }
        if (!current(pid, version)) return;
        if (includeCardIds.length) {
          if (!readOnlyTeam()) {
            for (const id of includeCardIds) changedCards.add(id);
            showPicker(true);
          }
          notice(`${e.message} ${clearedSelection}`);
        } else notice(e.message);
      } finally {
        if (current(pid, version)) {
          pending = null;
          sending = false;
          pick.disabled = Boolean(readOnlyTeam());
          sendButton.disabled = !!confirmation;
          if (action === 'chat') chatScope.checked = false;
          renderChat(epoch === historyEpoch ? state().assistantHistory : messages);
        }
      }
    }
    async function goProject(pid) {
      if (!pid || pid === project()) return true;
      return await ctx.switchProject(pid) !== false && pid === project() && !locked;
    }
    async function navigate(pid, open, r) {
      if (navigating || locked) return;
      navigating = true;
      try {
        if (!(await goProject(pid))) return;
        const version = projectVersion;
        if (await open() === false || !current(pid, version)) return;
        if (r) markRead([r]);
        if (!pinned) toggle(false);
      } finally { navigating = false; }
    }
    function openReference(ref) {
      if (!ref) return;
      const pid = ref.projectId || project();
      if (ref.kind === 'run') {
        const r = projectRuns(state()).find((item) => item.projectId === pid && item.runId === ref.id);
        return navigate(pid, () => ctx.openRunInFlow(ref.id, pid), r);
      }
      if (ref.kind === 'card') return navigate(pid, () => onOpenCard(ref.id, ref.rev));
    }
    async function handleButton(b) {
      const { pa, paTab, row, ref } = b.dataset;
      if (paTab) return selectTab(paTab);
      const r = rows[Number(row)], reply = messages[b.closest('[data-message]')?.dataset.message];
      switch (pa) {
        case 'close': toggle(false); return fab.focus({ preventScroll: true });
        case 'openCutIn': return openCutInModal({ existingProject: !!project() });
        case 'openSignalFlow': return (ctx.openSignalFlowSynthesizer || window.__awOpenSignalFlow)?.();
        case 'openExternalLib': return openImport(b.dataset.path);
        case 'goTeam': return navigate(project(), () => ctx.nav?.('team'));
        case 'teamItem': return navigate(project(), () =>
          ctx.focusTeamItem?.({ kind: b.dataset.kind, id: b.dataset.id }) || ctx.nav?.('team'));
        case 'togglePin':
          pinned = !pinned;
          save('pin', pinned ? '1' : '0');
          return pin.setAttribute('aria-pressed', String(pinned));
        case 'goFlow': return navigate(project(), () => ctx.nav('flow'));
        case 'markAllRead': return markRead(rows);
        case 'openRun': return navigate(r.projectId, () => ctx.openRunInFlow(r.runId, r.projectId), r);
        case 'continue': {
          const targetPid = r.projectId || project();
          if (!(await goProject(targetPid))) return;
          writable();
          const version = projectVersion;
          const detail = typeof ctx.getRun === 'function' ? await ctx.getRun(r.runId).catch(() => null) : null;
          if (!current(targetPid, version)) return;
          writable();
          const fullRun = detail || (state().runs || []).find((item) => item.id === r.runId);
          const steps = fullRun?.steps || [];
          const conclusion = checkVerdict(steps) || fullRun?.conclusionBrief || r.conclusionBrief;
          const next = r.nextStep || fullRun?.nextStep;
          const task = [
            `接续「${r.milestoneTitle || r.task || '专项分析'}」继续局部优化。`,
            next && '下一步　' + next,
            conclusion,
          ].filter(Boolean).join('\n').slice(0, 4000).replace(/[\uD800-\uDBFF]$/, '');
          const specDraft = specialist(task, 'auto');
          const source = fullRun?.coreArchRev ? fullRun : steps.find((step) => step.coreArchRev) || r;
          if (next && ctx.relaySources) {
            Object.assign(specDraft, ctx.relaySources({ ...source, nextStep: next }, specDraft.taskTier));
          } else if (source.coreArchRev) {
            specDraft.sourceArchRev = source.coreArchRev;
            if (source.coreBlockId) specDraft.sourceBlockId = source.coreBlockId;
          }
          if (fullRun) {
            const original = steps[0]?.coreBasis;
            if (original && selectableDrawings().some(([key, d]) => key === original && !d.stale && d.sourceCurrent !== false))
              specDraft.basis = original;
            specDraft.include = continuationCards(steps);
          }
          return ctx.startFlow(specDraft);
        }
        case 'prompt':
          if (sending || input.value.trim()) return input.focus();
          input.value = statusPrompt;
          mode.value = 'chat';
          return send();
        case 'reference': return openReference(reply?.refs?.[ref]);
        case 'clearAssistant': {
          if (sending || clearing) return;
          const pid = project(), version = projectVersion;
          clearing = true;
          try {
            await api({ action: 'clearAssistant', projectId: pid });
            if (current(pid, version)) {
              historyEpoch++;
              localImports.length = 0;
              state().assistantHistory = [];
              renderChat([]);
              await ctx.refresh(pid, true, true);
            }
          } finally { if (current(pid, version)) clearing = false; }
          return;
        }
        case 'saveReplyCard': return capture(reply.text, reply);
        case 'promoteReplyTask':
          writable();
          return ctx.startFlow(specialist(reply.text.slice(0, 4000).replace(/[\uD800-\uDBFF]$/, ''), reply.suggestedPreset || 'circuit'));
        case 'pickRefs': return showPicker(picker.hidden);
        case 'openModelRouting': return ctx.openModelRouting();
        case 'confirmDispatch': return send(true);
        case 'cancelDispatch': cancelDispatch(); return input.focus();
        case 'send': return send();
      }
    }
    panel.onclick = async (event) => {
      const b = event.target.closest('button');
      if (!b || locked || b.dataset.busy) return;
      const version = projectVersion;
      if (b.dataset.pa !== 'send') b.dataset.busy = '1';
      try { await handleButton(b); }
      catch (e) { if (!locked && version === projectVersion) tell(e.message); }
      finally { delete b.dataset.busy; }
    };
    input.onkeydown = (event) => {
      if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      if (!event.repeat) $('pmicAssistSend').click();
    };

    function environmentStatus(env) {
      if (!env?.configured) return '未配置（可直接手填模块名或点此配置服务器）';
      return env.mode === 'ssh' ? `已配置 SSH: ${env.sshHost}` : '已配置本地目录';
    }
    function environmentCard() {
      const env = state().cadenceEnv;
      return `<section class="panel pa-dialog"><h3>Cadence 服务器环境</h3>
        <div class="pa-row"><span>${h(environmentStatus(env))}</span>
        <button type="button" class="secondary" data-do="openCadenceEnv">${icon('settings')} 配置 Cadence 服务器连接</button></div>
        ${env?.lastCheck?.summary ? `<small>${h(env.lastCheck.summary)}</small>` : ''}</section>`;
    }
    const field = (name, title, value, hint, limit = 1024) => `<label>${h(title)}
      <input name="${name}" autocomplete="off" spellcheck="false" maxlength="${limit}" value="${h(value)}" placeholder="${h(hint)}"></label>`;
    function checkStatus(box, result) {
      if (!result) {
        box.dataset.tone = '';
        box.textContent = '尚未测试当前配置';
        return;
      }
      box.dataset.tone = result.ok ? 'good' : 'warn';
      box.innerHTML = `${h(result.summary || (result.ok ? '连接成功' : '连接未就绪'))}<br>` +
        ['python3', 'virtuoso', 'dbAccess', 'spectre'].map((name) => {
          const ok = !!result.tools?.[name];
          return `<span data-ok="${ok ? '1' : '0'}">${ok ? '✓' : '–'} ${name}</span>`;
        }).join('');
    }
    // Both secondary dialogs reuse #panel. Resume only the cut-in that opened this form.
    const cutInDraftKey = (back) => back?.unsaved ? project() || '_global' : '';
    function parkCutIn(back, form) {
      const dialog = $('panel');
      function release() {
        dialog.removeEventListener('close', restore);
        parkedCutInDraft = '';
      }
      function restore() {
        if (dialog.open && form.isConnected) return; // An earlier dialog's queued close event.
        release();
        if (!locked && !dialog.open && ctx.boundToProject(form)) openCutInModal(back);
      }
      parkedCutInDraft = cutInDraftKey(back);
      if (back) dialog.addEventListener('close', restore);
      return release;
    }
    function openCadenceEnvModal() {
      const env = state().cadenceEnv || {};
      const dialog = $('panel'), back = dialog.open && $('panelForm')?.cutIn?.();
      const body = `<div class="pa-dialog">
        <div class="pa-row"><label>连接方式<select name="mode">
          <option value="ssh">SSH 远端 EDA 服务器（如 IC261 免密别名）</option>
          <option value="local">本机 / 挂载工程目录</option></select></label></div>
        <div class="pa-row" data-mode="ssh">
          ${field('sshHost', 'SSH 主机别名', env.sshHost, '例如 IC261（复用本机 ~/.ssh 免密配置，零密码落盘）')}
          ${field('remoteToolsDir', '远端导出工具目录（可选）', env.remoteToolsDir, '例如 ~/EDA导出工具')}</div>
        <div class="pa-row" data-mode="local">${field('localRoot', '本机工程或网表根目录', env.localRoot, '例如 D:\\PMIC_Design\\Buck_V1')}</div>
        <div class="pa-check" role="status"></div>
        <div class="pa-row"><button type="button" class="secondary" id="testCadenceEnv" data-do="testCadenceEnv">测试连接与工具链</button>
        <span>仅复用本机 SSH 配置，不保存密码。</span></div></div>`;
      const form = modal('配置 Cadence 服务器连接', body, '保存环境配置', async () => {
        const res = await api({ action: 'saveCadenceEnv', ...values() });
        if (locked || !ctx.boundToProject(form)) return;
        release();
        close();
        if (back) openCutInModal({ ...back, environment: res.cadenceEnv });
        await ctx.refresh(project(), true, true);
        toast('已保存 Cadence 环境配置');
      });
      const release = parkCutIn(back, form);
      const fields = form.elements, status = form.querySelector('.pa-check');
      fields.mode.value = env.mode || 'ssh';
      function values() {
        const mode = fields.mode.value;
        return mode === 'ssh' ? { mode, sshHost: fields.sshHost.value.trim(), remoteToolsDir: fields.remoteToolsDir.value.trim() }
          : { mode, localRoot: fields.localRoot.value.trim() };
      }
      function changeMode() {
        for (const el of form.querySelectorAll('[data-mode]')) el.hidden = el.dataset.mode !== fields.mode.value;
      }
      changeMode();
      checkStatus(status, env.lastCheck);
      fields.mode.onchange = changeMode;
      const test = $('testCadenceEnv');
      let testEpoch = 0;
      form.oninput = () => {
        testEpoch++;
        test.disabled = false;
        checkStatus(status, null);
      };
      test.onclick = async (event) => {
        event.stopPropagation();
        const config = values(), epoch = ++testEpoch;
        const active = () => epoch === testEpoch && !locked && dialog.open && ctx.boundToProject(form);
        test.disabled = true;
        status.dataset.tone = '';
        status.textContent = '正在测试连接与工具链…';
        try {
          const result = await api({ action: 'testCadenceEnv', ...config });
          if (active()) checkStatus(status, result);
        } catch (e) {
          if (active()) checkStatus(status, { ok: false, summary: e.message });
        } finally { if (active()) test.disabled = false; }
      };
    }

    function openCutInModal({ existingProject = false, initialNote = '', draft, environment, unsaved = false } = {}) {
      if (locked) return;
      const pid = project(), binding = existingProject && state().projectCadence;
      const env = environment || state().cadenceEnv, data = draft || binding || {};
      const openExternalLibrary = ctx.openExternalLibrary || window.__awOpenExternalLibrary;
      const bind = !!pid && !projectReadOnly() && existingProject;
      const modes = [
        ['partial', '局部单点切入', '单模块极速专项'],
        ['takeover', '全盘接手整库', '顶层模块 + 导出网表反向建架构'],
        ['reference', '登记并挂载为参考设计库', '跨代 / 跨工艺架构演进'],
      ];
      const profiles = (state().pdkRegistry?.pdkProfiles || []).filter((p) => !p.archived);
      const pdkOptions = profiles.map((p) => `<option value="${h(p.id)}">${h(p.code)} · ${h(p.name)}</option>`).join('');
      const target = pid ? `<div class="pa-row pa-targets">
        <label><input type="radio" name="target" value="current" ${bind ? 'checked' : ''} ${projectReadOnly() ? 'disabled' : ''}><span>切入当前项目（绑定/切换模块）</span></label>
        <label><input type="radio" name="target" value="new" ${bind ? '' : 'checked'}><span>新建局部切入项目</span></label></div>` : '';
      const body = `<div class="pa-dialog">
        <div class="pa-presets pmic-cutin-kinds" role="radiogroup" aria-label="切入方式">
          ${modes.map(([kind, label, hint]) => `<label><input type="radio" name="cutInKind" value="${kind}" ${(draft?.cutInKind || 'partial') === kind ? 'checked' : ''}>
            <span><strong>${label}</strong><small>${hint}</small></span></label>`).join('')}
        </div>
        <section class="pa-step"><strong>1　Cadence 环境</strong>
          <div class="pa-row"><span id="paEnvironment">${h(environmentStatus(env))}</span>
            <button type="button" class="secondary" data-do="openCadenceEnv">${icon('settings')} 配置/测试服务器</button></div>${target}</section>
        <section class="pa-step"><strong>2　工程库与单元</strong>
          <div class="pa-row">${field('workspacePath', '项目库路径（cds.lib 或工程目录）', data.workspacePath ?? (env?.mode === 'local' ? env.localRoot : ''), '例如 ~/proj/pmic_buck/cds.lib 或工程根目录')}
            <button type="button" class="secondary" id="scanCadenceProject" data-do="scanCadenceProject">读取库与单元（只读）</button></div>
          <div class="pa-check" id="paScanStatus" role="status" hidden></div>
          <div id="paScanTarget" class="pa-target" hidden>
            <div class="pa-row"><strong>✓ 已读取工程库</strong>
              <button type="button" class="secondary mini" data-pa-manual-toggle aria-controls="paManualFields" aria-expanded="false">手动修改单元</button></div>
            <div class="pa-row" id="paLibraryChoices">
              <label>设计库<select name="libSelect" aria-label="设计库"></select></label>
              <label>模块单元<select name="cellSelect" aria-label="模块单元"></select></label></div>
            <dl class="pa-target-meta">
              <div><dt>当前目标</dt><dd data-pa-meta="target"></dd></div>
              <div><dt>可用视图</dt><dd data-pa-meta="views"></dd></div>
            </dl>
          </div>
          <div class="pa-row" id="paManualFields">${field('lib', '设计库名（lib）', data.lib, '支持手动填写', 255)}
            ${field('cell', '单元名（cell）', data.cell, '支持手动填写', 255)}</div>
          <details class="pmic-cutin-inventory" id="paInventory" hidden>
            <summary></summary>
            <label class="pa-check-inline"><input type="checkbox" name="hideTestbenches" ${draft?.hideTestbenches === false ? '' : 'checked'}>隐藏 tb_* 测试台单元</label>
            <ul></ul>
          </details>
        </section>
        <section class="pa-step" data-mode="partial"><strong>3　一键局部专项预设</strong>
          <div class="pa-presets">${presets.map(([k, title, hint]) => `<label>
            <input type="radio" name="preset" value="${k}" ${(data.preset || 'circuit') === k ? 'checked' : ''}>
            <span><strong>${title}</strong><small>${hint}</small></span></label>`).join('')}</div>
          <label class="pa-check-inline"><input type="checkbox" name="initSignalFlow"><span>同步按库单元与模块信息生成初始「信号流框图」（可在主控台/项目架构直接查看）</span></label>
        </section>
        <section class="pa-step" data-mode="whole" hidden>
          <strong id="paWholeTitle"></strong>
          <div class="pa-row">
            <label>顶层模块（topCell）<input name="topCell" maxlength="255" autocomplete="off" list="paTopChoices" value="${h(draft?.topCell ?? (bind ? state().projectProfile?.topCell : ''))}" placeholder="输入或从扫描结果选择"></label>
            <datalist id="paTopChoices"></datalist>
            <label>目标工艺库（可选）<select name="targetPdkId"><option value="">沿用项目设置</option>${pdkOptions}</select></label>
          </div>
          <div class="pa-step" data-mode="takeover">
            <div class="pa-row">
              <label>导出网表（可选）<input name="netlistPath" maxlength="512" list="paNetlistChoices" autocomplete="off" value="${h(draft?.netlistPath)}" placeholder="选择扫描结果或填写网表路径"></label>
              <datalist id="paNetlistChoices"></datalist>
              <label>或选本机网表（≤ 8 MiB）<input type="file" name="netlistFile" accept=".scs,.sp,.spi,.spice,.cir,.cdl,.net,.txt"></label>
            </div>
            <div class="pa-row" id="paUpload" hidden><span></span><button type="button" class="ghost mini">移除网表</button></div>
            <div class="pa-row"><button type="button" id="paParseNetlist" class="secondary mini">预览网表层次</button>
              <span>8–16 MiB 请填写本机、Samba 或 SSH 网表路径。未提供网表时，按库内单元生成待核框图。</span></div>
            <div class="pa-check pmic-cutin-hierarchy" id="paHierarchy" role="status" hidden></div>
          </div>
          <div class="pa-step" data-mode="reference" hidden>
            <div class="pa-row">${field('referenceName', '参考设计库名称', draft?.referenceName, '留空则使用扫描的设计库名', 80)}
              <label>参考库来源工艺<select name="referencePdkId"><option value="">未标工艺</option>${pdkOptions}</select></label>
            </div>
            <label class="pa-check-inline"><input type="checkbox" name="planArchitecture" ${draft?.planArchitecture ? 'checked' : ''}>挂载后前往 L1 跨代架构规划</label>
            <small>每个项目最多挂载 4 个参考库。跨工艺设计只供参考，复用前请核对目标工艺。</small>
          </div>
        </section>
        <div class="pa-row"><label>本次优化关注点 / 工况备注
          <textarea name="note" rows="2" maxlength="2000" placeholder="例如 5V→1.2V/3A，优化高侧驱动死区与 SW 负压振铃">${h(draft?.note ?? (initialNote || data.note || ''))}</textarea></label>
          ${field('name', '项目名称', data.name, '留空则按 库名_单元名_专项 自动命名', 80)}</div>
        ${openExternalLibrary ? '<div class="pa-row"><button type="button" class="secondary mini" id="paImportLibrary">📁 顺带导入外部知识库 / Skill 文件夹</button></div>' : ''}
        <small>切入后可从顶栏邀请同事。已加入团队的项目可从芯助的「团队」入口查看协同待办。</small>
        <div class="pa-submit-summary" id="paSubmitSummary" role="status"></div>
      </div>`;
      const form = modal('⚡ 已有项目切入与接手', body, '前往专项派工', submit, true);
      if (unsaved || environment || initialNote) form.dataset.unsaved = '1';
      const fields = form.elements, status = $('paScanStatus'), scan = $('scanCadenceProject');
      const importer = $('paImportLibrary');
      fields.initSignalFlow.checked = !!draft?.initSignalFlow;
      fields.targetPdkId.value = draft?.targetPdkId || '';
      fields.referencePdkId.value = draft?.referencePdkId || '';
      const inventory = $('paInventory'), parse = $('paParseNetlist'), hierarchy = $('paHierarchy'), upload = $('paUpload');
      const confirm = $('confirmAction'), onlyBind = document.createElement('button');
      const summary = $('paScanTarget'), manual = $('paManualFields'), edit = summary.querySelector('[data-pa-manual-toggle]');
      const targetMeta = summary.querySelector('[data-pa-meta="target"]'), viewsMeta = summary.querySelector('[data-pa-meta="views"]');
      const submitSummary = $('paSubmitSummary');
      onlyBind.className = 'secondary';
      onlyBind.id = 'pmicCutInOnly';
      confirm.before(onlyBind);
      const requestId = uid();
      let cdsLibPath = data.cdsLibPath || '', libraries = draft?.libraries || [], scanEpoch = 0, scanning = false;
      let fullInventory = !!draft?.fullInventory, netlists = draft?.netlists || [], localNetlist = draft?.localNetlist;
      let partialInventory = !!draft?.partialInventory;
      let baseline = draft?.baseline;
      let scanEnvGen = draft?.envGeneration ?? null;
      const envKey = (e) => JSON.stringify([e?.mode, e?.sshHost, e?.localRoot, e?.remoteToolsDir, e?.envGeneration, e?.environmentIdentity]);
      let environmentKey = draft?.environmentKey || envKey(env);
      const isBinding = () => fields.target?.value === 'current';
      const stillOpen = () => !locked && $('panel').open && ctx.boundToProject(form);
      const mode = () => fields.cutInKind.value;
      const library = () => libraries.find((l) => l.name === fields.lib.value.trim());
      const testbench = (c) => c.isTestbench || /^tb_/i.test(c.name);
      function updateMode() {
        const partial = mode() === 'partial', ref = mode() === 'reference';
        for (const el of form.querySelectorAll('[data-mode]'))
          el.hidden = el.dataset.mode === 'whole' ? partial : el.dataset.mode !== mode();
        if (pid) {
          form.querySelector('[name=target][value=current] + span').textContent = partial ? '切入当前项目（绑定/切换模块）'
            : ref ? '挂载到当前项目' : '在当前项目接手';
          form.querySelector('[name=target][value=new] + span').textContent = partial ? '新建局部切入项目' : '新建项目';
        }
        fields.cell.closest('label').hidden = fields.cellSelect.closest('label').hidden = !partial;
        viewsMeta.parentElement.hidden = !partial;
        $('paWholeTitle').textContent = ref ? '3　登记参考库并挂载' : '3　接手顶层与架构';
        fields.name.placeholder = partial ? '留空则按 库名_单元名_专项 自动命名' : '留空则自动命名';
        scan.textContent = partial ? '读取库与单元（只读）' : '读取整库清单（只读）';
        showManual(!manual.hidden);
        renderTarget();
        updateActions();
      }
      function renderSubmitSummary() {
        const kind = mode(), partial = kind === 'partial';
        const label = { partial: '局部切入', takeover: '整库接手', reference: '挂载参考库' }[kind];
        const lib = fields.lib.value.trim() || '待选设计库';
        const cell = partial ? fields.cell.value.trim() || '待选单元' : fields.topCell.value.trim() || '待指定顶层';
        const pdk = !partial && fields.targetPdkId.value ? fields.targetPdkId.selectedOptions[0].textContent
          : (isBinding() && state().projectProfile?.targetPdk?.code) || '暂不绑定';
        const parts = [label, isBinding() ? '当前项目' : '新建项目', `${lib} / ${cell}`, `工艺 ${pdk}`];
        if (kind === 'takeover') parts.push(localNetlist || fields.netlistPath.value.trim()
          ? '已选网表 → 解析实例层次' : '未选网表 → 按单元生成待核框图');
        setText(submitSummary, parts.join(' · '));
      }
      function updateActions() {
        const [key, label] = presets.find(([id]) => id === fields.preset.value);
        fields.name.closest('label').hidden = isBinding();
        fields.targetPdkId.options[0].textContent = isBinding() ? '沿用项目设置' : '暂不绑定';
        onlyBind.hidden = mode() !== 'partial' || key === 'shell_only';
        onlyBind.type = onlyBind.hidden ? 'button' : 'submit';
        onlyBind.disabled = scanning || onlyBind.hidden;
        confirm.disabled = scan.disabled = parse.disabled = scanning;
        for (const radio of fields.cutInKind) radio.disabled = scanning;
        if (importer) importer.disabled = scanning;
        onlyBind.textContent = isBinding() ? '仅更新绑定' : '仅创建并进入项目';
        confirm.textContent = onlyBind.hidden ? onlyBind.textContent : `${isBinding() ? '绑定' : '创建'}并前往${label}派工`;
        if (mode() === 'takeover') confirm.textContent = isBinding() ? '接手整库' : '创建并接手整库';
        if (mode() === 'reference') confirm.textContent = fields.planArchitecture.checked ? '挂载并前往 L1 规划' : '登记并挂载参考库';
        renderSubmitSummary();
      }
      for (const radio of fields.cutInKind) radio.onchange = updateMode;
      for (const radio of form.querySelectorAll('[name="target"], [name="preset"], [name="planArchitecture"]')) radio.onchange = updateActions;
      form.addEventListener('submit', (event) => {
        if (!scanning) return;
        event.preventDefault();
        event.stopImmediatePropagation();
      }, true);
      function values() {
        return { workspacePath: fields.workspacePath.value.trim(), cdsLibPath, lib: fields.lib.value.trim(),
          ...(scanEnvGen != null ? { envGeneration: scanEnvGen } : {}),
          cell: fields.cell.value.trim(), note: fields.note.value.trim(), preset: fields.preset.value };
      }
      form.cutIn = () => ({
        existingProject: isBinding(), initialNote, unsaved: !!form.dataset.unsaved,
        draft: { ...values(), name: fields.name.value, note: fields.note.value, environmentKey,
          cutInKind: mode(), targetPdkId: fields.targetPdkId.value, topCell: fields.topCell.value,
          netlistPath: fields.netlistPath.value, localNetlist, fullInventory, partialInventory, baseline, netlists,
          hideTestbenches: fields.hideTestbenches.checked,
          referenceName: fields.referenceName.value, referencePdkId: fields.referencePdkId.value, planArchitecture: fields.planArchitecture.checked,
          initSignalFlow: fields.initSignalFlow.checked, libraries: scanning ? [] : libraries,
          libOrigin: fields.lib.dataset.scanOrigin, cellOrigin: fields.cell.dataset.scanOrigin },
      });
      if (importer) importer.onclick = async () => {
        const back = form.cutIn(), version = projectVersion;
        // Polling can run after the original form closes but before the importer opens.
        const key = cutInDraftKey(back);
        parkedCutInDraft = key;
        close();
        try { await openExternalLibrary(); }
        catch (e) { tell(e.message); }
        finally { if (parkedCutInDraft === key) parkedCutInDraft = ''; }
        if (!current(pid, version)) return;
        if ($('panel').open) parkCutIn(back, $('panelForm'));
        else openCutInModal(back);
      };
      function showManual(show) {
        manual.hidden = !show;
        edit.setAttribute('aria-expanded', String(show));
        edit.textContent = show ? '收起手动修改' : mode() === 'partial' ? '手动修改单元' : '手动修改库名';
      }
      edit.onclick = () => showManual(manual.hidden);
      function renderInventory() {
        const cells = library()?.cells || [];
        inventory.hidden = mode() === 'partial' || !cells.length;
        if (inventory.hidden) return $('paTopChoices').replaceChildren();
        const visible = fields.hideTestbenches.checked ? cells.filter((c) => !testbench(c)) : cells;
        const label = !fullInventory ? '局部结果 · 请重读整库' : partialInventory ? '清单可能不完整' : '整库清单';
        inventory.querySelector('summary').textContent = `${label} · ${cells.length} 个单元（显示 ${visible.length} 个）`;
        $('paTopChoices').replaceChildren(...visible.map((c) => new Option(c.name, c.name)));
        inventory.querySelector('ul').innerHTML = visible.map((c) =>
          `<li><b>${h(c.name)}${testbench(c) ? ' · 测试台' : ''}</b><span>${h(c.views?.join(' · ') || '未列出视图')}</span></li>`).join('');
      }
      fields.hideTestbenches.onchange = renderInventory;
      function renderTarget() {
        hierarchy.hidden = true;
        renderInventory();
        renderSubmitSummary();
        if (summary.hidden) return;
        const lib = fields.lib.value.trim() || '未选择', cells = library()?.cells;
        if (mode() !== 'partial') {
          setText(targetMeta, cells ? `${lib} · 共 ${cells.length} 个单元` : `${lib} · 未匹配扫描结果`);
          return;
        }
        const cell = fields.cell.value.trim(), match = cells?.find((c) => c.name === cell);
        setText(targetMeta, `${lib} / ${cell || '未选择'}`);
        setText(viewsMeta, match?.views?.join(' · ') || '未匹配扫描结果');
      }
      for (const field of [fields.lib, fields.cell]) {
        const origin = draft?.[field.name + 'Origin'] || (field.value && (cdsLibPath ? 'scan' : 'manual'));
        if (origin) field.dataset.scanOrigin = origin;
        field.oninput = () => {
          field.dataset.scanOrigin = 'manual';
          if (field === fields.lib) {
            fields.libSelect.value = field.value.trim();
            populateCells();
          }
          fields.cellSelect.value = fields.cell.value.trim();
          renderTarget();
        };
      }
      function scanned(field, value) {
        field.value = value;
        field.dataset.scanOrigin = 'scan';
      }
      function populateCells() {
        const library = libraries[fields.libSelect.selectedIndex];
        fields.cellSelect.replaceChildren(...(library?.cells || []).map((c) =>
          new Option(c.name + (c.views?.length ? ` · ${c.views.join(', ')}` : ''), c.name)));
      }
      function showLibraries(message, restoring = false) {
        status.dataset.tone = partialInventory ? 'warn' : 'good';
        status.textContent = message || `已读取 ${libraries.length} 个设计库`;
        status.hidden = summary.hidden = false;
        fields.libSelect.replaceChildren(...libraries.map((lib) => new Option(lib.name, lib.name)));
        $('paNetlistChoices').replaceChildren(...netlists.filter((path) => !/\.(vcsv|psf)$/i.test(path)).map((path) => new Option(path, path)));
        const reconcile = (field, select) => {
          const prior = field.value.trim();
          if (field.dataset.scanOrigin === 'manual') select.value = prior;
          else {
            if ([...select.options].some((option) => option.value === prior)) select.value = prior;
            scanned(field, select.value);
          }
        };
        reconcile(fields.lib, fields.libSelect);
        populateCells();
        reconcile(fields.cell, fields.cellSelect);
        renderTarget();
        showManual(restoring || !fields.libSelect.value || !fields.cellSelect.value);
      }
      function scannedModules(lib, whole = false, cells = library()?.cells || []) {
        // Project only bare Cadence identifiers, never scan metadata or path components.
        const clean = (name) => typeof name === 'string' && /^[\p{L}\p{N}_$][\p{L}\p{N}_$.+-]{0,254}$/u.test(name);
        return cells.filter((cell) => (!cell.lib || cell.lib === lib) && clean(cell.name)).slice(0, whole ? 1000 : 24)
          .map((c) => ({ name: c.name, views: Array.isArray(c.views) ? c.views.filter(clean) : [],
            ...(whole ? { isTestbench: !!testbench(c) } : {}) }));
      }
      fields.libSelect.onchange = () => {
        scanned(fields.lib, fields.libSelect.value);
        populateCells();
        fields.cellSelect.onchange();
      };
      fields.cellSelect.onchange = () => {
        scanned(fields.cell, fields.cellSelect.value);
        renderTarget();
      };
      function clearScan() {
        scanEpoch++;
        status.hidden = summary.hidden = true;
        showManual(true);
        libraries = [];
        fullInventory = false;
        partialInventory = false;
        baseline = null;
        if (netlists.includes(fields.netlistPath.value)) fields.netlistPath.value = '';
        netlists = [];
        $('paNetlistChoices').replaceChildren();
        fields.libSelect.replaceChildren();
        fields.cellSelect.replaceChildren();
        cdsLibPath = '';
        scanEnvGen = null;
        for (const field of [fields.lib, fields.cell]) {
          if (field.dataset.scanOrigin !== 'scan') continue;
          field.value = '';
          delete field.dataset.scanOrigin;
        }
        renderTarget();
      }
      function scanWarning(message, result) {
        clearScan();
        cdsLibPath = result?.cdsLibPath || '';
        scanEnvGen = result?.envGeneration ?? null;
        status.hidden = false;
        status.dataset.tone = 'warn';
        status.textContent = message;
      }
      fields.workspacePath.oninput = clearScan;
      form.syncCadence = (next) => {
        if (envKey(next) === environmentKey) return;
        environmentKey = envKey(next);
        setText($('paEnvironment'), environmentStatus(next));
        clearScan();
      };
      function chooseNetlist(file) {
        localNetlist = file;
        upload.hidden = !file;
        upload.querySelector('span').textContent = file?.name || '';
        if (file) fields.netlistPath.value = '';
        else fields.netlistFile.value = '';
        hierarchy.hidden = true;
        renderSubmitSummary();
      }
      fields.netlistFile.onchange = () => chooseNetlist(fields.netlistFile.files[0]);
      upload.querySelector('button').onclick = () => chooseNetlist(null);
      fields.netlistPath.oninput = () => chooseNetlist(null);
      fields.topCell.oninput = () => { hierarchy.hidden = true; renderSubmitSummary(); };
      fields.targetPdkId.onchange = renderSubmitSummary;
      chooseNetlist(localNetlist);
      async function netlistArgs() {
        if (!localNetlist) {
          const netlistPath = fields.netlistPath.value.trim();
          return netlistPath ? { netlistPath } : {};
        }
        const file = localNetlist;
        if (file.size > 8 * 1024 * 1024) throw Error('上传上限为 8 MiB。若网表不超过 16 MiB，请改填本机、Samba 或 SSH 网表路径。');
        const netlistContent = await file.text();
        if (!netlistContent.trim() || netlistContent.includes('\0')) throw Error('请选择非空的文本格式网表。');
        return { netlistContent, netlistFilename: file.name };
      }
      function cutInRequest(payload) {
        // Escaped control characters can expand an otherwise valid upload beyond the HTTP limit.
        if (payload.netlistContent && new Blob([JSON.stringify(payload)]).size > 12 * 1024 * 1024)
          throw Error('该网表编码后超过传输上限，请改填本机、Samba 或 SSH 网表路径。');
        return api(payload);
      }
      parse.onclick = async () => {
        if (scanning) return;
        if (!localNetlist && !fields.netlistPath.value.trim()) return tell('请填写网表路径或选择本机网表。');
        const epoch = ++scanEpoch, file = localNetlist;
        const args = { workspacePath: fields.workspacePath.value.trim(), lib: fields.lib.value.trim(), topCell: fields.topCell.value.trim() };
        const path = fields.netlistPath.value;
        const current = () => stillOpen() && epoch === scanEpoch && file === localNetlist &&
          fields.netlistPath.value === path && fields.topCell.value.trim() === args.topCell && fields.lib.value.trim() === args.lib;
        scanning = true;
        updateActions();
        hierarchy.hidden = false;
        hierarchy.dataset.tone = '';
        hierarchy.textContent = '正在只读解析网表…';
        try {
          const source = await netlistArgs();
          if (!current()) return;
          const res = await cutInRequest({ action: 'scanCadenceProject', ...args, ...source });
          if (!current()) return;
          const result = res.hierarchy;
          if (!result?.ok) throw Error('未取得网表层次，请检查网表格式与顶层模块。');
          if (!args.topCell && result.topCell && result.topCell !== 'TOP') fields.topCell.value = result.topCell;
          const blocks = result.projectedBlocks || [];
          hierarchy.dataset.tone = result.needsVerify ? 'warn' : 'good';
          hierarchy.textContent = [`顶层 ${result.topCell} · ${blocks.length} 个模块 · ${result.projectedFlows?.length || 0} 条连线`,
            blocks.map((b) => b.name).join('、'), ...(result.warnings || [])].filter(Boolean).join('\n');
        } catch (e) {
          if (!current()) return;
          hierarchy.dataset.tone = 'warn';
          hierarchy.textContent = e.message;
        } finally {
          scanning = false;
          if (stillOpen()) updateActions();
        }
      };
      updateMode();
      if (environment || environmentKey !== envKey(env)) {
        environmentKey = envKey(env);
        clearScan();
      } else if (libraries.length) showLibraries('', true);
      scan.onclick = async (event) => {
        event.stopPropagation();
        if (scanning) return;
        const workspacePath = fields.workspacePath.value.trim();
        if (!workspacePath) return tell('请填写项目库路径，也可以直接手填库名和单元名。');
        const epoch = ++scanEpoch, current = () => stillOpen() && epoch === scanEpoch;
        const whole = mode() !== 'partial';
        scanning = summary.hidden = true;
        hierarchy.hidden = inventory.hidden = true;
        showManual(true);
        updateActions();
        status.hidden = false;
        status.dataset.tone = '';
        status.textContent = '正在只读扫描工程库…';
        try {
          const res = whole ? await ctx.registryScan(workspacePath, '', current)
            : await api({ action: 'scanCadenceProject', workspacePath });
          if (!current()) return;
          libraries = res.libraries || [];
          netlists = res.netlists || [];
          fullInventory = whole;
          partialInventory = whole && res.partial;
          baseline = whole && !res.partial && res.libraryFingerprint ?
            { libraryFingerprint: res.libraryFingerprint, cellDigests: res.cellDigests } : null;
          if (whole && res.cells?.length) {
            const grouped = new Map();
            for (const cell of res.cells) {
              const lib = cell.lib || (libraries.length === 1 && libraries[0].name);
              if (!lib) continue;
              if (!grouped.has(lib)) grouped.set(lib, []);
              grouped.get(lib).push(cell);
            }
            for (const [name, cells] of grouped) {
              const lib = libraries.find((item) => item.name === name);
              if (lib) lib.cells = cells;
              else libraries.push({ name, cells });
            }
          }
          form.dataset.unsaved = '1';
          if (!libraries.length) return scanWarning(res.summary || '未找到设计库，可手动填写。', res);
          cdsLibPath = res.cdsLibPath || '';
          scanEnvGen = res.envGeneration ?? null;
          showLibraries(res.summary);
          if (whole) {
            // Include the next inputs and the sticky action bar in the visible area.
            const title = $('paWholeTitle'), last = mode() === 'takeover' ? parse : fields.targetPdkId;
            const below = last.getBoundingClientRect().bottom - title.getBoundingClientRect().bottom;
            title.style.scrollMarginBottom = `${below + (confirm.closest('.actions')?.offsetHeight || 0) + 8}px`;
            const behavior = matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth';
            title.scrollIntoView({ block: 'nearest', behavior });
          }
        } catch (e) {
          if (current()) scanWarning(e.message);
        } finally {
          scanning = false;
          if (stillOpen()) updateActions();
        }
      };
      async function submit(fd, active, submitter) {
        const existing = isBinding(), args = values();
        const kind = mode(), ref = kind === 'reference', planArchitecture = ref && fields.planArchitecture.checked;
        if (existing) writable();
        if (args.note.length > 2000) throw Error('请将本次工况备注精简至 2000 字以内。');
        if (kind !== 'partial') {
          if (!args.lib) throw Error('请选择设计库。');
          const topCell = fields.topCell.value.trim();
          if (!ref && !topCell) throw Error('请选择或填写接手的顶层模块。');
          Object.assign(args, { cutInKind: kind, preset: 'shell_only', topCell, cell: topCell, requestId });
          if (fields.targetPdkId.value) args.targetPdkId = fields.targetPdkId.value;
          // The workspace scan shares a 1000-cell cap across libraries. Watch needs one library's baseline.
          if (!baseline || libraries.length > 1 || !library()?.cells?.length) {
            const epoch = scanEpoch;
            const snapshot = await ctx.registryScan(args.workspacePath, args.lib, () => stillOpen() && epoch === scanEpoch);
            if (!stillOpen()) return;
            if (!snapshot || epoch !== scanEpoch || (scanEnvGen != null && snapshot.envGeneration !== scanEnvGen))
              throw Error('工程库已变化，请重新核对接手范围。');
            const cells = snapshot.cells || [];
            args.scannedModules = scannedModules(args.lib, true, cells);
            if (snapshot.envGeneration != null) args.envGeneration = snapshot.envGeneration;
            if (snapshot.cdsLibPath) args.cdsLibPath = snapshot.cdsLibPath;
            if (!snapshot.partial) {
              if (baseline && library()?.cells?.length && cells.length &&
                  (cells.length !== library().cells.length ||
                   Object.entries(snapshot.cellDigests || {}).some(([k, v]) => baseline.cellDigests?.[k] !== v)))
                throw Error('清单已变化或不完整，请重新读取整库后核对。');
              Object.assign(args, { libraryFingerprint: snapshot.libraryFingerprint, cellDigests: snapshot.cellDigests });
            }
          } else {
            args.scannedModules = scannedModules(args.lib, true);
            Object.assign(args, baseline);
          }
          if (ref) {
            if (!args.scannedModules.length) throw Error('未找到该设计库的单元，请核对库名后重新读取。');
            if (existing && state().projectProfile?.references?.length >= 4)
              throw Error('已挂载 4 个参考设计库，请先在项目档案中取消一个关联。');
            args.registerAsReference = true;
            args.referenceName = fields.referenceName.value.trim() || args.lib;
            args.referencePdkCode = profiles.find((p) => p.id === fields.referencePdkId.value)?.code || '';
          } else {
            const epoch = scanEpoch;
            Object.assign(args, await netlistArgs());
            if (!stillOpen()) return;
            if (epoch !== scanEpoch) throw Error('工程库已变化，请重新核对接手范围。');
            if (!args.netlistContent && !args.netlistPath && !args.scannedModules.some((c) => !c.isTestbench))
              throw Error('请先读取整库清单，或提供导出网表以建立架构。');
          }
        }
        if (!existing) {
          // This form is being saved. Ask only about other drafts a project switch would discard.
          const unsaved = form.dataset.unsaved;
          delete form.dataset.unsaved;
          try { if (!ctx.canSwitch()) return; }
          finally { if (unsaved) form.dataset.unsaved = unsaved; }
        }
        if (kind === 'partial' && fields.initSignalFlow.checked) {
          args.initSignalFlow = true;
          args.scannedModules = scannedModules(args.lib);
        }
        if (!pid && state().assistantHistory?.length > 0) args.inheritGlobalChat = true;
        const result = await cutInRequest(existing ? { action: 'bindProjectCadence', projectId: pid, ...args }
          : { action: 'quickCutInProject', name: fields.name.value.trim(), requestId, ...args });
        if (locked || !ctx.boundToProject(form)) return;
        const targetId = existing ? pid : result.projectId;
        if (!targetId) throw Error('未收到项目编号，请刷新项目列表核对。');
        if (initialNote && input.value === initialNote) {
          input.value = '';
          drafts.delete(pid || '_global');
        }
        close();
        await ctx.refresh(targetId, true);
        if (locked || project() !== targetId) return;
        if (planArchitecture)
          ctx.startFlow({ ...(result.presetSpec || {}), deliveryTarget: 'architecture', taskTier: 'system' });
        else if (ref) toast('参考设计库已登记并挂载到项目');
        else if (kind === 'takeover') toast(result.architectureRev ? `已接手整库，请核对架构 V${result.architectureRev}` : '已接手整库，请核对项目档案');
        else if (submitter !== onlyBind && args.preset !== 'shell_only' && result.presetSpec)
          ctx.startFlow(result.presetSpec);
        else toast(existing ? '已更新当前项目的工程库绑定' : '已进入局部切入项目');
        if (args.inheritGlobalChat) {
          toggle(true);
          selectTab('chat');
        }
      }
    }

    function lock() {
      locked = true;
      events.abort();
      placementObserver.disconnect();
      fab.remove();
      input.value = '';
      pending = null;
      rows = messages = [];
      localImports.length = 0;
      parkedCutInDraft = '';
      drafts.clear();
      picked.clear();
      changedCards.clear();
      confirmation = null;
      lastQuestion.clear();
      basis = '';
      root.replaceChildren();
      root.remove();
    }
    const hasParkedDraft = () => Boolean(parkedCutInDraft);
    function hasDraft() {
      return hasParkedDraft() || !!input.value.trim() || [...drafts.values()].some((draft) => draft.text.trim());
    }
    return { sync, toggle, lock, dropProject, openCutInModal, openCadenceEnvModal, environmentCard, hasDraft, hasParkedDraft };
  };
})();
