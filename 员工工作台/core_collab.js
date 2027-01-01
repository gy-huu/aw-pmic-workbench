/* Room UI only ever talks to the authenticated local management API. */
(() => {
  'use strict';
  const short = { circuit: '电路', layout: '版图', architecture: '架构', verification: '验证' };
  const stages = { open: '待接单', accepted: '修改中', clarify: '待补充', declined: '不采纳', delivered: '待回验', verified: '已闭环' };
  const verbs = { accept: '接单', clarify: '要求补充', supplement: '补充资料', decline: '不采纳',
    deliver: '绑定新版交接', verify: '确认回验闭环', reopen: '打回重改', comment: '留言' };
  const filters = { all: '全部', mine: '待我处理', sent: '我发出的', closed: '已闭环' };
  const verificationScope = '「验证与测试」席位仅负责项目顶层整体验证签核；各模块的本机独立验证（如版图后仿自验、前仿波形比对）与跨模块电路微调在每台工作台永久开放，不会被职责认领锁住，确认效果前暂不同步主线。';
  const pin = ({ id, subject, rev, major, sha }) => ({ id, subject, rev, major, sha });
  const sameVersion = (a, b) => a && b && a.rev === b.rev && a.sha === b.sha;
  const sameDelivery = (d, pin) => d?.state === 'delivered' && !!d.resolvedMaterial &&
    d.resolvedMaterial.id === pin.id && d.resolvedMaterial.rev === pin.rev && d.resolvedMaterial.sha === pin.sha;
  const seated = (r) => Boolean(r?.enabled && !r.readOnly &&
    ('me' in r ? r.me : r.members?.some((m) => m.memberId === r.memberId)));
  const domains = (room) => seated(room) ? (room?.members?.find((m) => m.memberId === room.memberId)?.domains || []) : [];
  const holder = (r, domain) => r?.members?.find((m) => m.domains.includes(domain));
  const hasHolder = (r, domain) => Boolean(holder(r, domain));
  const owns = (r, d) => domains(r).includes(d.toDomain);
  const canAdoptSketch = (r, d) => d.proposalSketch && d.state !== 'declined' &&
    domains(r).includes(d.proposalSketch.domain || d.toDomain);
  const author = (r, d) => hasHolder(r, d.fromDomain)
    ? domains(r).includes(d.fromDomain)
    : Boolean(r?.isHost);
  const pending = (r) => (r?.demands || []).filter((d) =>
    (owns(r, d) && d.state === 'open') || (author(r, d) && ['delivered', 'clarify'].includes(d.state)));
  const incomingTakeovers = (r) => (r?.takeovers || []).filter((t) =>
    t.state === 'pending' && domains(r).includes(t.domain));
  const proposalStates = { needs_detail: '需上传者补充细节', pending: '待负责人确认合入', approved: '已结合入库', declined: '未采纳' };
  const proposalVerbs = { create: '新建', merge: '合并', revise: '修订', retire: '撤回' };
  const decisions = { approve: '批准结合入库并同步全员', needs_detail: '通知上传者补充细节', decline: '暂不采纳' };
  const decisionLabel = (p, decision) => p.op === 'retire' && decision === 'approve'
    ? '批准撤回并同步全员' : decisions[decision];
  const cardKinds = { note: '随手记', rule: '工作规范', target: '设计指标', decision: '设计决定',
    evidence: '原始依据', lesson: '设计经验', counterexample: '反例', question: '待解问题' };
  const openProposal = (p) => p.state === 'needs_detail' || p.state === 'pending';
  const isProposalUploader = (r, p) => Boolean(seated(r) && (p.fromMemberId === r.memberId ||
    (!hasHolder(r, p.fromDomain) ? r.isHost : domains(r).includes(p.fromDomain))));
  const owner = (d) => [short[d.domain || d.remoteDomain], d.ownerName || d.remoteAuthor].filter(Boolean).join('·');
  function badge(r) {
    if (!r?.enabled) return '个人项目 · 邀请同事';
    return '团队项目 · ' + r.members.length + ' 人';
  }
  function connection(r) {
    if (!r?.enabled) return '';
    if (r.catchingUp) return r.paused ? '初始同步已暂停' : '同步初始资料中';
    if (!seated(r)) return '本机只读';
    if (r.blocked || r.conflicts.length) return '同步冲突 · ' + (r.blocked + r.conflicts.length) + ' 项';
    if (r.paused) return '已暂停同步';
    if (!r.online) return '离线待同步 · ' + r.pending + ' 项待发';
    return '在线 ' + r.members.filter((m) => m.online).length + ' 人';
  }

  window.CoreCollab = function setup(ui) {
    const { $, h, field, option, btn, tag, note, empty, modal, close, toast, heading, mutation, refresh,
      clamp = h, titleLink = (op, text, id) => btn(op, text, id, 'textlink'),
      pmic, isSpecBaselineCard, specEditorKinds, knowledgeKinds, baselineTags, reusableTags = (tags) => tags,
      project, nav, render, uid, smallDate, reviews, sandboxes, state, openReview, startFlow, defaultTask, referenceKey } = ui;
    const room = () => state().collab || {};
    const canApproveKnowledge = (r = room()) => seated(r) && (r.isHost || domains(r).includes('architecture'));
    const pendingKnowledge = (r = room()) => (r?.cardProposals || []).filter((p) =>
      (p.state === 'needs_detail' && isProposalUploader(r, p)) || (p.state === 'pending' && canApproveKnowledge(r)));
    const pendingCount = (r = room()) => pendingKnowledge(r).length + pending(r).length + incomingTakeovers(r).length;
    const attention = (r = room()) => [
      ...pendingKnowledge(r).map((p) => ['teamProposalFocus', p.id,
        p.state === 'needs_detail' ? '需补充知识细节' : '待合入项目知识', p.card?.title || p.targetCode || '项目知识提案']),
      ...incomingTakeovers(r).map((t) => ['teamTakeoverFocus', t.id, '申请接手' + short[t.domain],
        t.fromName + ' 申请接手' + r.domains[t.domain]]),
      ...pending(r).map((d) => ['teamFocus', d.id,
        d.state === 'open' ? '待我接单' : d.state === 'clarify' ? '待我补充' : '待我回验', d.title]),
    ];
    const writable = (m) => m.origin !== 'peer' && (!room().enabled || (
      domains(room()).includes(m.domain) && m.ownerId === room().memberId));
    const cardFlag = (c) => c.peerReadOnly ? tag('共享 · 来自 ' + owner(c) + ' · ' + c.remoteCode, 'info')
      : c.shared ? tag('已共享', 'ok') : '';
    let filter = 'all', inviteTimer;
    const cancelInvite = () => clearTimeout(inviteTimer);
    const select = (label, key, options, required = true) =>
      '<label class="form-group"><span>' + h(label) + '</span><select name="' + key + '"' + (required ? ' required' : '') + '>' +
        options + '</select></label>';
    const choices = (keys) => keys.map((d) => option(d, room().domains[d])).join('');
    const seats = (keys, checked = false, occupied = null) => {
      const legend = occupied ? '申请接手已有模块（原负责人同意后自动打包同步规范与基线）'
        : checked ? '认领职责域 · 首项为主岗' : '直接认领空缺职责域（可选）';
      return '<fieldset class="team-domains"><legend>' + legend + '</legend>' + keys.map((k) =>
        '<label class="check"><input name="' + (occupied ? 'requestDomains' : 'domains') + '" value="' + h(k) +
        '" type="checkbox"' + (checked ? ' checked' : '') + '><span>' +
        h(room().domains[k] + (occupied?.[k] ? ' · 当前由 ' + occupied[k] + ' 托管' : '')) + '</span></label>'
      ).join('') + '</fieldset>';
    };
    const requestNote = () => field('接手说明（可选）', 'note', '', 300, '如 前仿收敛，接手版图布局与匹配');
    const requested = (r, k) => (r.takeovers || []).some((t) =>
      t.state === 'pending' && t.domain === k && t.fromMemberId === r.memberId);
    const commands = (d) => {
      const r = room(), target = owns(r, d), mine = author(r, d), mode = d.state;
      const op = (key, css = 'mini') => btn('teamCommand', verbs[key], d.id, css, 'data-op="' + key + '"');
      const controls = [];
      if (target && ['open', 'clarify'].includes(mode)) controls.push(op('accept', 'primary mini'));
      if (target && mode === 'accepted') controls.push(btn('teamAI', '转入本机 AI 研发', d.id, 'secondary mini'),
        op('deliver', 'primary mini'));
      if (target && ['open', 'accepted'].includes(mode)) controls.push(op('clarify', 'ghost mini'));
      if (target && ['open', 'accepted', 'clarify'].includes(mode)) controls.push(op('decline', 'ghost mini'));
      if (mine && mode === 'clarify') controls.push(op('supplement', 'primary mini'));
      if (mine && mode === 'delivered' && d.resolvedMaterial) {
        const m = d.resolvedMaterial;
        const version = `data-material="${h(m.id)}" data-rev="${h(m.rev)}" data-sha="${h(m.sha)}"`;
        controls.push(btn('teamCommand', verbs.verify, d.id, 'primary mini', `data-op="verify" ${version}`),
          btn('teamCommand', verbs.reopen, d.id, 'ghost mini', `data-op="reopen" ${version}`));
      }
      if (mine || target) controls.push(op('comment', 'ghost mini'));
      return controls.join('');
    };
    const demandTile = (d, focus) => {
      const r = room(), m = d.targetMaterial, delivered = d.resolvedMaterial;
      const latest = d.comments.at(-1);
      const key = 'demand:' + d.id;
      const comment = (c, index) => '<div class="team-event"><b>' + h(c.name) + ' · ' + h(verbs[c.op]) +
        '</b> <small>' + h(smallDate(c.at)) + '</small>' +
        (c.sketchTitle ? clamp('附' + short[c.sketchDomain] + '稿 · ' + c.sketchTitle, key + ':sketch:' + index, 2) : '') +
        clamp(c.note, key + ':comment:' + index, 3) + '</div>';
      return `<article class="tile team-demand ${focus ? 'team-needs' : ''}" id="${h(d.id)}" data-demand="${h(d.id)}">
        <div class="row"><div class="cardline"><span class="mono">${h(d.code)}</span>
        ${tag(short[d.fromDomain] + ' → ' + short[d.toDomain], 'info')}${d.priority === 'urgent' ? tag('关键阻塞', 'issue') : ''}</div>
        ${tag(stages[d.state], focus ? 'warn' : d.state === 'verified' ? 'ok' : '')}</div>
        ${clamp(d.title, key + ':title', 2, 'h3', '')}<small>${h(d.fromName)} · ${h(smallDate(d.at))}</small>
        ${clamp(d.body, key + ':body', 4, 'div', 'wrap team-body')}
        ${d.acceptance ? clamp(d.acceptance, key + ':acceptance', 3, 'div', 'wrap team-criteria', '回验条件') : ''}
        <div class="hero-act">
        ${d.sourceMaterial ? btn('reviewOpen', '关联定稿 · ' + d.sourceMaterial.subject + ' V' + d.sourceMaterial.major, d.sourceMaterial.id, 'mini ghost') : ''}
        ${d.proposalSketch ? btn('teamSketch', '查看随单推演示意稿 · ' + d.proposalSketch.title, d.id, 'mini secondary') : ''}
        ${canAdoptSketch(r, d) ? btn('teamAdoptSketch', '采纳示意建本域候选', d.id, 'mini ghost') : ''}
        ${m ? btn('teamDrawing', m.subject + ' · V' + m.major, d.id, 'mini ghost') : ''}
        ${delivered ? btn('teamResult', '打开 V' + delivered.major + ' 图纸与参数对照回验', d.id, 'mini secondary') : ''}</div>
        ${d.anchors.map((a, i) => btn('teamDrawing', a.label, d.id, 'textlink team-anchor', 'data-idx="' + i + '"')).join('')}
        ${d.comments.length > 1 ? '<details><summary>往返记录 · ' + (d.comments.length - 1) + '</summary>' +
          d.comments.slice(0, -1).map(comment).join('') + '</details>' : ''}
        ${latest ? comment(latest, d.comments.length - 1) : ''}
        <div class="tail">${commands(d)}</div></article>`;
    };
    function keyringWarning() {
      const error = room().keyringError;
      if (!error) return '';
      return '<div class="hint attn stack" role="alert"><strong>本机协同密钥库损坏，无法正常配对或同步。</strong>' +
        (typeof error === 'string' ? '<div class="wrap">' + h(error) + '</div>' : '') +
        '<div>清理会断开本机所有团队连接，成员副本转为只读。主机需释放旧席位，再与同事重新配对。</div>' +
        '<div>' + btn('collabClearCorruptKeys', '清理损坏的协同密钥库', '', 'danger mini') + '</div></div>';
    }
    function setupPage() {
      return heading('团队协同', '每个人使用自己的工作台和模型，只交接选定的现行依据和留版图纸。') +
        keyringWarning() + note(verificationScope) +
        `<div class="team-start">
          <section class="panel stack strong"><div class="kicker">项目主机</div><h2>邀请同事加入当前项目</h2>
          <p>用当前项目名称和目标建房，选择一张内网网卡。建房后项目将一直保留团队属性，由本机负责到项目结束。</p>
          <div>${project() ? btn('teamHost', '邀请同事加入', '', 'primary') : btn('project', '先建立本机项目', '', 'primary')}</div></section>
          <section class="panel stack"><div class="kicker">团队成员</div><h2>加入同事的项目</h2>
          <p>向主机索取一次性配对码，认领空缺职责域或申请接手已有模块。加入后会自动同步团队交接记录。</p>
          <div>${btn('teamJoin', '输入配对码加入同事项目', '', 'secondary')}</div></section>
        </div><section class="panel team-privacy"><h2>交接范围</h2><p>团队共享项目名称和目标、职责席位、交接的知识卡与已批准材料，以及协同需求和留言。${pmic ? '主机或架构席位可主动同步项目架构与信号流图。' : ''}沙盒稿仅在你选中并同步时随单发送示意副本。候选、模型设置、读取权限与执行过程保留在本机。</p></section>`;
    }
    function roster(r) {
      const available = Object.keys(r.domains).filter((k) => !hasHolder(r, k));
      const members = r.members.map((m) => {
        const seat = (k, op) => btn('teamSeat', (op === 'release' ? '释放 ' : '分配 ') + short[k], m.memberId,
          'mini plain', 'data-op="' + op + '" data-domain="' + k + '"');
        const isHostSeat = m.isHost || (r.isHost && m.memberId === r.memberId);
        const adjust = r.isHost && ((isHostSeat && m.domains.length <= 1 ? '' :
          m.domains.map((k) => seat(k, 'release')).join('')) + available.map((k) => seat(k, 'assign')).join('') +
          (!isHostSeat && m.domains.length === 0
            ? btn('teamSeat', '移除成员', m.memberId, 'mini plain', 'data-op="remove" data-domain=""') : ''));
        const admin = adjust ? '<details><summary>调整席位</summary><div class="hero-act">' + adjust + '</div></details>' : '';
        const requests = !seated(r) || m.memberId === r.memberId ? '' : m.domains.filter((k) => !requested(r, k))
          .map((k) => btn('teamTakeoverReq', '申请接手' + short[k], k, 'mini secondary')).join('');
        return `<div class="team-seat"><div class="row"><b>${h(m.name)} ${m.isHost ? '· 主机' : ''}</b>
          ${tag(m.memberId === r.memberId ? '本机' : m.online ? '在线' : '离线', m.online ? 'ok' : '')}</div>
          <p>${h(m.domains.length ? m.domains.map((k) => r.domains[k]).join(' · ') : '已接入 · 待接手职责域')}</p>
          ${requests ? '<div class="buttonbar">' + requests + '</div>' : ''}${admin}</div>`;
      }).join('');
      return `<section class="panel team-room"><div class="panel-head"><h2>房间与职责席位</h2>${tag('序号 ' + r.lastSeq)}</div>
        <div class="mono">${h(r.ip)}:${h(r.port)}</div>${members}
        <p class="subtext">空缺　${h(available.map((k) => r.domains[k]).join('、') || '无')}</p>
        ${r.issue && r.issue !== r.keyringError ? note(r.issue, true) : ''}${r.blocked ? note('主机未接受 ' + r.blocked + ' 项修改，已保留本机记录。请核对职责域和版本。', true) : ''}
        ${r.conflicts.length ? note('同名对象归属冲突。已保留本机材料并隔离相关交接，事件序号 ' + r.conflicts.join('、') + '。请协调负责人另取对象名。', true) : ''}
        <div class="hero-act">${r.isHost && r.online ? btn('teamInvite', '生成 10 分钟一次性配对码', '', 'secondary') : ''}
        ${r.isHost ? btn('teamRebind', '更换监听网卡', '', 'ghost mini', 'title="🔄 更换监听网卡 / 端口"') : ''}
        ${(seated(r) || r.catchingUp || r.pending) ? btn('teamSync', r.paused ? '恢复同步' : '立即同步', '', 'mini') : ''}
        ${r.paused || !seated(r) ? '' : btn('teamPause', '暂停连接', '', 'plain mini')}
        ${!r.isHost && seated(r) ? btn('teamLeave', '退出团队', '', 'danger mini') : ''}</div>
        ${!seated(r) && !r.catchingUp ? note('本机已无团队席位，交接资料仅供查阅。') : ''}</section>`;
    }
    function history(r) {
      const events = (r?.history || []).filter((e) => e.kind === 'joined' || e.kind === 'left');
      if (!events.length) return '';
      const entry = (e) => {
        const handed = (e.domains || []).map((k) => short[k] || k).join('、');
        const transfer = e.kind === 'left' && e.to && handed ? ' → ' + e.to : '';
        return `<div class="team-event" data-event="${e.kind}">
          <b>${h(e.name)} ${e.kind === 'joined' ? '加入团队' : '退出团队'}</b> <small>${h(smallDate(e.at))}</small>
          ${handed ? '<div>' + h(handed + transfer) + '</div>' : ''}</div>`;
      };
      return `<section class="panel team-history"><h2>团队变动</h2>${events.slice(0, 5).map(entry).join('')}
        ${events.length > 5 ? '<details><summary>更早记录 · ' + (events.length - 5) + '</summary>' +
          events.slice(5).map(entry).join('') + '</details>' : ''}</section>`;
    }
    function leave(r) {
      if (r.isHost || !seated(r)) throw Error('只有在册的非主机成员可以退出团队。');
      const recipients = r.members.filter((m) => m.online && !m.isHost && m.memberId !== r.memberId);
      const assigned = domains(r).map((k) => r.domains[k]).join('、');
      modal('退出团队 · ' + state().project.name,
        note('退出后，已交付的图纸和知识保留在团队历史中，本机保留只读副本。进行中的接手申请将作废。', true) +
        (assigned ? '<p>待移交职责域　' + h(assigned) + '</p>' : '<p>当前没有负责的职责域。</p>') +
        select('职责交接给', 'to', option('', '交回主机', '') +
          recipients.map((m) => option(m.memberId, m.name)).join(''), false),
        '确认退出团队', async (fd, form) => {
          const latest = room(), to = fd.get('to');
          if (latest.isHost || latest.memberId !== r.memberId || !seated(latest) ||
              domains(latest).join() !== domains(r).join())
            throw Error('团队席位已变化，请重新核对职责域。');
          if (to && !latest.members.some((m) => m.memberId === to && m.online && m.memberId !== r.memberId))
            throw Error('接手成员已离线或离开团队，请重新选择。');
          return submit({ action: 'collabLeave', ...(to ? { to } : {}) },
            '已提交退出与职责交接，请以团队记录为准。', form);
        });
    }
    function takeoverPanel(r) {
      const all = r.takeovers || [];
      if (!all.length) return '';
      const waiting = all.filter((t) => t.state === 'pending');
      const recent = all.filter((t) => t.state !== 'pending').slice(0, 5);
      const mine = incomingTakeovers(r);
      const tile = (t) => {
        const decide = mine.includes(t);
        const status = t.state === 'approved' ? '已移交' : t.state === 'declined' ? '暂不移交'
          : decide ? '待我处理' : '待负责人确认';
        return `<article class="tile team-takeover ${decide ? 'team-needs' : ''}" id="${h(t.id)}" data-takeover="${h(t.id)}">
          <div class="row"><strong>${h(t.fromName)} 申请接手${h(r.domains[t.domain])}</strong>
          ${tag(status, decide ? 'warn' : t.state === 'approved' ? 'ok' : '')}</div>
          <small class="muted">原负责人 · ${h(t.ownerName)}　${h(smallDate(t.updatedAt || t.at))}</small>
          ${t.note ? clamp(t.note, 'takeover:' + t.id, 3, 'p') : ''}
          ${t.decisionNote ? clamp('回复 · ' + t.decisionNote, 'takeover:' + t.id + ':reply', 3, 'p') : ''}
          ${t.state === 'approved' ? '<p class="subtext">已交接 ' + h(t.bundledCards) + ' 张现行卡、' + h(t.bundledMaterials) + ' 份基线图纸。</p>' : ''}
          ${decide ? '<div class="hero-act">' +
            btn('teamTakeoverDecide', '同意移交并自动打包交接', t.id, 'primary mini', 'data-decision="approve"') +
            btn('teamTakeoverDecide', '暂不移交', t.id, 'ghost mini', 'data-decision="decline"') + '</div>' : ''}
          </article>`;
      };
      return `<section class="panel team-takeovers"><div class="panel-head"><h2>模块接手申请</h2>
        ${tag('待我处理 ' + mine.length, mine.length ? 'warn' : '')}</div>
        <div class="cv-list">${waiting.map(tile).join('')}
        ${recent.length ? '<details><summary>近期处理记录 · ' + recent.length + '</summary>' + recent.map(tile).join('') + '</details>' : ''}
        </div></section>`;
    }
    function proposalAudit(p, links = true) {
      if (!p.audit || p.op === 'retire') return '';
      const a = p.audit;
      const labels = { conflict: '存在冲突', needs_detail: '需补充细节', duplicate: '疑似重复', merge: '建议合并',
        clear: '未发现冲突', clean: '未发现冲突' };
      const hits = pmic ? [...(a.conflicts || []), ...(a.related || [])] : (a.related || a.conflicts || []);
      const seen = new Set();
      const related = hits.map((item) => {
        if (pmic) {
          const key = item.id || item.code || JSON.stringify([item.title, item.why || item.issue]);
          if (seen.has(key)) return '';
          seen.add(key);
        }
        const card = state().cards.find((c) => c.id === item.id && c.shared);
        const label = [item.code || card?.code, item.title || card?.title, item.why || item.issue].filter(Boolean).join(' · ');
        return '<div>' + (links && card ? titleLink('card', label, card.id, p.id, false) : h(label)) + '</div>';
      }).join('');
      const summary = a.summary || a.combined?.summary;
      return `<div class="wrap team-criteria"><b>AI 查重 · ${h(labels[a.verdict] || '已检查')}</b>
        ${summary ? '<div>' + h(summary) + '</div>' : ''}${related}
        ${(a.questions || []).map((q) => '<div>' + h(q) + '</div>').join('')}</div>`;
    }
    function proposalTiles(r, proposals, mine) {
      const tile = (p) => {
        const c = p.card || {}, key = 'proposal:' + p.id;
        const resolved = state().cards.find((item) => item.id === p.resolvedCardId && item.shared);
        const target = p.targetCode ? ' · ' + p.targetCode + ' R' + p.baseRev : '';
        const comments = (p.comments || []).map((entry, i) => `<div class="team-event">
          <b>${h(entry.name)} · ${h(decisionLabel(p, entry.decision) || '补充细节')}</b> <small>${h(smallDate(entry.at))}</small>
          ${entry.note ? clamp(entry.note, key + ':comment:' + i, 3) : ''}</div>`);
        const latest = comments.pop();
        const controls = [];
        if (openProposal(p) && isProposalUploader(r, p))
          controls.push(btn('teamProposalSupplement', '补充细节并重检', p.id, 'secondary mini'));
        if (openProposal(p) && canApproveKnowledge(r)) {
          for (const decision of Object.keys(decisions))
            controls.push(btn('teamProposalDecide', decisionLabel(p, decision), p.id, decision === 'approve' ? 'primary mini' : 'ghost mini',
              'data-decision="' + decision + '"'));
        }
        return `<article class="tile team-demand ${mine.has(p) ? 'team-needs' : ''}" id="${h(p.id)}" data-proposal="${h(p.id)}">
          <div class="row">${tag(proposalVerbs[p.op] + target, 'info')}
          ${tag(p.op === 'retire' && p.state === 'approved' ? '已撤回' : proposalStates[p.state],
            mine.has(p) ? 'warn' : p.state === 'approved' ? 'ok' : '')}</div>
          ${clamp(c.title || p.targetCode || '项目知识提案', key + ':title', 2, 'h3', '')}
          <small>${h(p.fromName)} · ${h(r.domains[p.fromDomain])} · ${h(smallDate(p.updatedAt || p.at))}</small>
          ${c.body ? clamp(c.body, key + ':body', 4, 'div', 'wrap team-body') : ''}
          ${c.scope ? clamp(c.scope, key + ':scope', 3, 'div', 'wrap team-body', '适用范围') : ''}
          ${p.reason ? clamp(p.reason, key + ':reason', 3, 'div', 'wrap team-body', '提报原因') : ''}
          ${proposalAudit(p)}
          ${comments.length ? '<details><summary>往返记录 · ' + comments.length + '</summary>' + comments.join('') + '</details>' : ''}
          ${latest || ''}
          ${resolved ? btn('card', (pmic && isSpecBaselineCard(c) ? '查看规格条目 · ' : '查看项目知识 · ') +
            resolved.code + ' R' + p.resolvedRev, resolved.id, 'textlink', 'data-rev="' + h(p.resolvedRev) + '"') : ''}
          ${controls.length ? '<div class="tail">' + controls.join('') + '</div>' : ''}</article>`;
      };
      return proposals.map(tile).join('');
    }
    if (pmic) window.document?.addEventListener('toggle', ({ target }) => {
      if (!target.open || !target.matches('details[data-team-closed]')) return;
      const r = room();
      const closed = (r.cardProposals || []).filter((p) => !openProposal(p));
      target.insertAdjacentHTML('beforeend', proposalTiles(r, closed, new Set()));
      delete target.dataset.teamClosed;
    }, true);
    function proposalPanel(r) {
      const all = r.cardProposals || [];
      if (!all.length) return '';
      const mine = new Set(pendingKnowledge(r));
      const closed = all.filter((p) => !openProposal(p));
      const lazy = pmic && closed.length > 6;
      return `<section class="panel team-takeovers"><div class="panel-head"><h2>共同项目知识 · 查重与合入协同</h2>
        ${tag('待我处理 ' + mine.size, mine.size ? 'warn' : '')}</div>
        <div class="cv-list">${proposalTiles(r, all.filter(openProposal), mine)}
        ${closed.length ? '<details' + (lazy ? ' data-team-closed' : '') + '><summary>处理记录 · ' + closed.length +
          '</summary>' + (lazy ? '' : proposalTiles(r, closed, mine)) + '</details>' : ''}
        </div></section>`;
    }
    function sharedArchitecturePanel(r) {
      const a = r.sharedArchitecture;
      if (!pmic || !a) return '';
      const counts = ['片内模块 ' + (a.topology?.blocks?.length || 0), '信号流 ' + (a.topology?.flows?.length || 0)];
      if (a.openRisks?.length) counts.push('待核风险 ' + a.openRisks.length);
      return `<section class="panel stack"><h2>团队共享架构与信号流图 · V${h(a.rev)}</h2>
        ${clamp(a.title, 'team-architecture:title', 2, 'strong', 'wrap')}
        <small class="muted">${h([a.authorName, smallDate(a.at)].filter(Boolean).join(' · '))}</small>
        <div class="subtext">${h(counts.join(' · '))}</div>
        <div>${btn('nav', '查看项目架构 →', 'arch', 'plain mini')}</div></section>`;
    }
    function page() {
      const r = room();
      if (!r.enabled) return setupPage();
      const mine = new Set(pending(r));
      const list = r.demands.filter((d) => filter === 'all' || (filter === 'mine' && mine.has(d)) ||
        (filter === 'sent' && d.fromMemberId === r.memberId) || (filter === 'closed' && d.state === 'verified'));
      const canAsk = canCoSync();
      const drawings = reviews().filter((i) => i.shared && i.isCurrent);
      const propose = !domains(r).length ? '' : pmic
        ? btn('teamProposalNew', '提报项目规格', 'specs', 'secondary') + btn('teamProposalNew', '提报模块经验', 'memory', 'secondary')
        : btn('teamProposalNew', '提报项目知识', '', 'secondary');
      return heading('团队协同', '从图纸定位问题，交给对应负责人修改。新版交接后，由发起人回验。',
        (!r.isHost && seated(r) ? btn('teamRetarget', '🔗 更新主机地址', '', 'secondary') : '') + propose +
        btn('teamCoSync', '定稿并联合同步给负责人', '', 'secondary', canAsk ? '' : 'disabled') +
        btn('teamNew', '＋ 新建协同需求', '', 'primary', canAsk ? '' : 'disabled')) +
        keyringWarning() + `<div class="grid"><div class="stack">${proposalPanel(r)}${takeoverPanel(r)}<section class="panel"><div class="panel-head"><h2>协同需求</h2>
        ${tag('待我处理 ' + mine.size, mine.size ? 'warn' : '')}</div>
        <div class="filters">${Object.entries(filters).map(([key, label]) => btn('teamFilter', label, key, filter === key ? 'sel' : '')).join('')}</div>
        <div class="cv-list">${list.map((d) => demandTile(d, mine.has(d))).join('') || empty('暂无匹配的需求', canAsk
          ? '可以新建需求，或在同事的交接图纸上点选对象。' : !domains(r).length
            ? '接手职责域后即可发起协同需求。等待期间可以在本机沙盒推演。' : '请邀请同事认领或接手职责域。')}</div></section></div>
        <div class="stack">${roster(r)}${sharedArchitecturePanel(r)}${history(r)}<section class="panel"><div class="panel-head"><h2>当前交接图纸</h2>${btn('nav', '全部版本 →', 'review', 'plain mini')}</div>
        ${drawings.map((m) => '<div class="lineage"><small>' + h(owner(m)) + '</small><div>' + titleLink('reviewOpen', m.subject + ' · V' + m.major, m.id, 'team', false) + '</div></div>').join('') || empty('暂无团队留版')}
        </section><section class="panel"><h2>共享依据</h2>${state().cards.filter((c) => c.shared).map((c) =>
          '<div class="lineage">' + cardFlag(c) + '<div>' + titleLink('card', c.code + ' · ' + c.title, c.id, 'team', false) + '</div></div>').join('') || empty('暂无共享知识卡')}</section></div></div>`;
    }
    // Join and address updates can include a one-time code. Keep it out of DOM attributes.
    const submittedPayloads = new WeakMap();
    async function submit(d, message, form) {
      const current = ui.guardUI();
      if (form) {
        const payload = JSON.stringify(d);
        if (!form.dataset.rid || submittedPayloads.get(form) !== payload) {
          form.dataset.rid = uid();
          submittedPayloads.set(form, payload);
        }
      }
      const result = await mutation(d, form ? form.dataset.rid : uid());
      if (!current()) return;
      if ($('panel').open) close();
      if (d.action === 'createDemand' || d.action === 'collabCoSync') filter = 'all';
      const target = d.action === 'collabJoin' && result.projectId ? result.projectId : project();
      if (!(await refresh(target, true))) return;
      if (d.action === 'collabJoin' || d.action === 'collabCoSync') nav('team');
      toast(typeof message === 'function' ? message(result) : message);
      return result;
    }
    function endpoint(fd, allowAuto = false) {
      const ip = (fd.get('ip') || '').trim(), port = (fd.get('port') || '').trim() || '0';
      if (!ip) throw Error('请填写主机的内网 IPv4。');
      if (!/^\d{1,5}$/.test(port) || Number(port) > 65535 || (!allowAuto && !Number(port)))
        throw Error('协同端口须为 ' + (allowAuto ? '0' : '1') + ' 至 65535 的整数。');
      return { ip, port: Number(port) };
    }
    async function host(rebind = false) {
      if (rebind && !room().isHost) throw Error('只有项目主机可以更换监听网卡。');
      const current = ui.guardUI();
      const { addresses = [], addressDetails } = await mutation({ action: 'collabAddresses' });
      if (!current()) return;
      const adapters = addressDetails?.length
        ? [...addressDetails].sort((a, b) => Number(!!b.recommended) - Number(!!a.recommended))
        : addresses.map((ip) => ({ ip }));
      if (!adapters.length) throw Error('没有可用的内网 IPv4，请先连接公司内网。');
      const options = adapters.map((item) => option(item.ip, item.label ? item.ip + ' · ' + item.label : item.ip,
        rebind ? room().ip : '')).join('');
      const network = '<div class="cols">' + select('本机私有内网 IPv4', 'ip', options) +
        field('协同端口（0 自动选择）', 'port', rebind ? room().port : '0', 5) + '</div>' +
        note('同事无法连接时，请检查 Windows 防火墙是否已在专用或域网络放行 runtime\\pythonw.exe。');
      if (rebind) {
        return modal('🔄 更换监听网卡 / 端口',
          note('当前地址 ' + room().ip + ':' + room().port + '。更换后保留原房间、成员与交接记录。请告知已加入的同事在「更新主机地址」中填写新地址或使用新配对码。') + network,
          '确认更换', (fd, f) => submit({ action: 'collabRebind', ...endpoint(fd, true) },
            (result) => '已更换监听地址 · ' + result.ip + ':' + result.port, f));
      }
      modal('建立团队项目 · 主机设置',
        note('项目将共享名称和目标。由本机负责到项目结束，主机不能退出。已有未分域的图纸归入你的主职责域。') +
        network + field('我的姓名', 'name', '', 40, '如 李工', 0, true) +
        note('默认启用全功能工作台。留出空缺席位时，开房会自动共享符合条件的现行项目知识。本人知识保留在本机。认领全部职责域后，同事仍可申请接手模块。') +
        '<label class="checkline"><input type="checkbox" name="shareArchitecture" checked><span>开房时同步当前项目架构与信号流图（若本机已保存架构）</span></label>' +
        note(verificationScope) +
        seats(Object.keys(room().domains), true), '建立团队房间', async (fd, f) => {
          const domains = fd.getAll('domains');
          if (!domains.length) throw Error('请至少认领一个职责域。');
          return submit({ action: 'collabHost', ...endpoint(fd, true), name: fd.get('name'), shareArchitecture: fd.has('shareArchitecture'),
            domains, ...(domains.length < 4 ? { autoShareCards: true } : {}) }, '房间已开启，可以邀请同事。', f);
        });
    }
    function retarget(r) {
      if (r.isHost || !seated(r)) throw Error('只有在册的非主机成员可以更新主机地址。');
      const pid = project();
      modal('🔗 更新主机连接地址',
        note('粘贴本房间的新配对码，或留空并填写主机的新内网地址与端口。填写配对码时将忽略下方地址。') +
        '<label class="form-group"><span>新配对码（可选）</span><input name="code" type="password" autocomplete="off" maxlength="180" placeholder="AW12@..."></label>' +
        '<div class="cols">' + field('内网 IPv4', 'ip', r.ip, 15) + field('协同端口', 'port', r.port, 5) + '</div>',
        '更新主机地址', (fd, form) => {
          const latest = room(), code = (fd.get('code') || '').trim();
          if (project() !== pid || latest.isHost || !seated(latest) || latest.memberId !== r.memberId)
            throw Error('项目或团队席位已变化，请重新核对。');
          return submit({ action: 'collabRetarget', ...(code ? { code } : endpoint(fd)) }, '已更新主机连接地址。', form);
        });
    }
    function join() {
      if (!ui.canSwitch()) return;
      modal('输入配对码加入同事项目',
        '<label class="form-group"><span>一次性配对码</span><input name="code" type="password" required autocomplete="off" maxlength="180"></label>' +
        note('仅连接内网主机。配对码 10 分钟内有效，请通过可信渠道获取。'), '核对职责席位', async (fd, f) => {
          const code = fd.get('code').trim(), current = ui.guardUI();
          f.elements.code.value = '';
          const info = await mutation({ action: 'collabInspect', code });
          if (!current()) return;
          const occupied = Object.keys(info.occupied || {});
          if (!info.domains.length && !occupied.length) throw Error('目前没有可认领或申请接手的职责域，请联系主机调整席位。');
          const same = state().projects.find((p) => p.name === info.name);
          modal('加入 · ' + info.name, (project() ? select('项目保存方式', 'binding',
            option('', '新建独立本机项目', same ? project() : '') +
            option(project(), '绑定当前项目并采用团队名称和目标', same?.id || ''), false) : '') +
            note('保留本机私有卡和任务。绑定时会采用团队项目名和目标，旧目标仍可追溯。') +
            field('我的姓名', 'name', '', 40, '如 钱工', 0, true) +
            note(verificationScope) +
            (info.domains.length ? seats(info.domains) : '') +
            (occupied.length ? seats(occupied, false, info.occupied) + requestNote() : ''),
            '确认加入', async (data, form) => {
              const vacant = data.getAll('domains'), requestDomains = data.getAll('requestDomains');
              if (!vacant.length && !requestDomains.length)
                throw Error('请至少认领一个空缺职责域，或勾选要申请接手的模块。');
              return submit({ action: 'collabJoin', code, projectId: data.get('binding') || '',
                name: data.get('name'), domains: vacant, ...(requestDomains.length ? { requestDomains, note: data.get('note') || '' } : {}) },
              '已加入，正在追平团队记录。', form);
            });
        });
    }
    function expireInvite(button) {
      button.disabled = true;
      button.textContent = '配对码已过期，请重新生成';
    }
    async function invite() {
      const current = ui.guardUI();
      const result = await mutation({ action: 'collabInvite' });
      if (!current()) return;
      modal('一次性配对码', note('仅此处展示。10 分钟内可使用一次，重新生成将使旧码失效。') +
        '<input aria-label="一次性配对码" id="teamCode" autocomplete="off" readonly>' + btn('teamCopy', '复制配对码', '', 'primary'));
      const input = $('teamCode'), copy = input.form.querySelector('[data-do="teamCopy"]');
      input.value = result.code;
      inviteTimer = setTimeout(() => {
        input.value = '';
        expireInvite(copy);
      }, result.expiresIn * 1000);
    }
    const targets = (r, selected) => r.members.filter((m) => m.memberId !== r.memberId)
      .flatMap((m) => m.domains.map((d) => option(d, r.domains[d] + ' · ' + m.name, selected))).join('');
    const priority = () => select('优先级', 'priority', option('normal', '常规协同') + option('urgent', '关键阻塞'));
    function ask() {
      const r = room();
      modal('新建协同需求', select('发起职责域', 'fromDomain', choices(domains(r))) +
        select('目标职责域', 'toDomain', targets(r)) + priority() +
        field('标题', 'title', '', 160, '要修改的接口或指标', 0, true) +
        field('需求与原因', 'body', '', 6000, '', 5, true) + field('回验条件', 'acceptance', '', 2000, '', 3),
      '发出需求', (fd, f) => submit({ action: 'createDemand', demand: Object.fromEntries(fd) }, '需求已记录。', f));
    }
    function canCoSync(s = null) {
      const r = room(), mine = domains(r);
      if (!r.enabled || r.catchingUp || !mine.length) return false;
      return s ? (!mine.includes(s.domain) && hasHolder(r, s.domain))
        : r.members.some((m) => m.memberId !== r.memberId && m.domains.length > 0);
    }
    function coSync(sandbox = null) {
      const r = room(), pid = project();
      if (!r.enabled || !domains(r).length) throw Error('请先认领或接手发起职责域。');
      if (r.catchingUp) throw Error('正在同步初始资料，请稍后重试。');
      const to = sandbox?.domain || r.members.find((m) => m.memberId !== r.memberId && m.domains.length)?.domains[0];
      if (!to || domains(r).includes(to) || !hasHolder(r, to))
        throw Error('目标职责域还没有其他负责人，请先确认团队席位。');
      const baseHash = sandbox?.baseHash || sandbox?.basisSha;
      const approved = reviews().filter((m) => m.state === 'approved').map((m) => ({ ...m }));
      const base = baseHash && approved.find((m) =>
        m.domain === to && m.shared && m.origin === 'peer' && m.sha === baseHash);
      const drawings = approved.filter((m) => m.isCurrent || m === base);
      const drafts = (sandboxes() || []).map((s) => ({ ...s }));
      if (sandbox && !sameVersion(sandbox, drafts.find((s) => s.id === sandbox.id)))
        throw Error('沙盒稿已变化，请重新打开后同步。');
      const sourceOptions = (domain) => option('', '不额外绑定本方图纸') + drawings
        .filter((m) => m.domain === domain && writable(m))
        .map((m) => option(m.id, m.subject + ' V' + m.major + (m.shared ? ' · 已共享' : ' · 尚未共享，将一并正式交接'))).join('');
      const selections = new Map();
      const selectedDraft = (domain) => selections.get(domain) ?? (domain === sandbox?.domain ? sandbox.id : '');
      const sketchOptions = (domain) => {
        const selected = selectedDraft(domain);
        return option('', '不附带沙盒示意稿', selected) + drafts.filter((s) => s.domain === domain)
          .map((s) => option(s.id, s.title + ' · r' + s.rev, selected)).join('');
      };
      const targetOptions = (domain) => {
        const selected = base && base.domain === domain && selectedDraft(domain) === sandbox.id ? base.id : '';
        const peers = drawings.filter((m) => m.domain === domain && m.shared && m.origin === 'peer' &&
          (m.isCurrent || m.id === selected));
        return option('', '不关联对方图纸', selected) + peers
          .map((m) => option(m.id, m.subject + ' V' + m.major + (m.isCurrent ? '' : ' · 沙盒原基线'), selected)).join('');
      };
      const form = modal('定稿并联合同步给负责人',
        note('需求与所选附件将同步给协同团队。正式新版按留版交接，沙盒只发送示意副本，供负责人参考。') +
        '<div class="cols">' + select('发起职责域', 'fromDomain', choices(domains(r))) +
        select('目标职责域', 'toDomain', targets(r, to)) +
        select('一并交接本方正式新版（可选）', 'materialId', sourceOptions(domains(r)[0]), false) +
        select('附带本机沙盒示意稿（可选）', 'sandboxId', sketchOptions(to), false) +
        select(base && !base.isCurrent ? '关联对方基线图纸（可选）' : '关联对方现行图纸（可选）', 'targetMaterial', targetOptions(to), false) +
        priority() + '</div>' +
        field('标题', 'title', sandbox?.title || '', 160, '要修改的接口或指标', 0, true) +
        field('需求与原因', 'body', sandbox?.summary || '', 6000, '', 4, true) +
        field('回验条件', 'acceptance', '', 2000, '', 2),
      '确认联合同步', async (fd, f) => {
        const { materialId, sandboxId, targetMaterial, ...demand } = Object.fromEntries(fd);
        const { fromDomain, toDomain } = demand;
        // Recheck the selected versions here and pin them for the server-side write.
        const stillOpen = ui.guardUI();
        const latest = await ui.api({ read: 'reviews', project: pid });
        if (!stillOpen()) return;
        const current = room();
        if (!domains(current).includes(fromDomain) || domains(current).includes(toDomain) ||
            !hasHolder(current, toDomain) || holder(current, toDomain).memberId !== holder(r, toDomain)?.memberId)
          throw Error('当前项目或职责席位已变，请重新核对后同步。');
        const drawing = (id) => {
          if (!id) return null;
          const item = latest.items.find((m) => m.id === id);
          const originalBase = base && !base.isCurrent && base.id === id && sandboxId === sandbox.id;
          if (!item || (!item.isCurrent && !originalBase) || item.state !== 'approved' ||
              !sameVersion(item, drawings.find((m) => m.id === id)))
            throw Error('图纸已变化，请重新打开后同步。');
          return item;
        };
        const source = drawing(materialId), target = drawing(targetMaterial);
        const draft = (latest.sandboxes || []).find((s) => s.id === sandboxId);
        if ((source && (!writable(source) || source.domain !== fromDomain)) ||
            (target && (!target.shared || target.origin !== 'peer' || target.domain !== toDomain)) ||
            (sandboxId && (draft?.domain !== toDomain || !sameVersion(draft, drafts.find((s) => s.id === sandboxId)))))
          throw Error('图纸或沙盒稿已变化，请重新打开后同步。');
        if (target) demand.targetMaterial = pin(target);
        return submit({
          action: 'collabCoSync', materialId, sandboxId, demand,
          ...(source ? { materialRev: source.rev, materialSha: source.sha } : {}),
          ...(draft ? { sandboxRev: draft.rev, sandboxSha: draft.sha } : {}),
        }, '联合同步需求已记录。', f);
      });
      const el = form.elements;
      let previous = sandbox;
      const updateSketch = () => {
        const next = drafts.find((s) => s.id === el.sandboxId.value);
        for (const [name, key] of [['title', 'title'], ['body', 'summary']]) {
          if (!el[name].value || el[name].value === previous?.[key]) el[name].value = next?.[key] || '';
        }
        el.title.dispatchEvent(new Event('input'));
        previous = next;
      };
      let manualTarget = false;
      el.targetMaterial.onchange = () => { manualTarget = true; };
      el.sandboxId.onchange = () => {
        selections.set(el.toDomain.value, el.sandboxId.value);
        if (base && (!manualTarget || (!base.isCurrent && el.targetMaterial.value === base.id)))
          el.targetMaterial.innerHTML = targetOptions(el.toDomain.value);
        updateSketch();
      };
      el.fromDomain.onchange = () => { el.materialId.innerHTML = sourceOptions(el.fromDomain.value); };
      el.toDomain.onchange = () => {
        manualTarget = false;
        el.targetMaterial.innerHTML = targetOptions(el.toDomain.value);
        el.sandboxId.innerHTML = sketchOptions(el.toDomain.value);
        updateSketch();
      };
    }
    function proposalCards(p, isSpec) {
      const shared = state().cards.filter((c) => c.shared && c.library !== 'personal' && c.state === 'active');
      // References can cross sections, but a stale card can only be the subject of its own revision.
      const refs = shared.filter((c) => !c.stale);
      const targets = shared.filter((c) => (!pmic || isSpecBaselineCard(c) === isSpec) &&
        (!c.stale || (p.op === 'revise' && p.targetId && c.id === p.targetId)));
      return { targets, refs };
    }
    const proposalCaption = (item) => item.code + (item.remoteCode && item.remoteCode !== item.code ? '（来源 ' + item.remoteCode + '）' : '') +
      ' · R' + item.rev + ' · ' + item.title;
    const proposalTargets = (p, cards, isSpec, required = false) =>
      (required ? '' : option('', isSpec ? '新建独立项目规格' : '新建独立项目知识', p.targetId)) +
      cards.targets.map((item) => option(item.id, proposalCaption(item), p.targetId)).join('');
    const proposalKinds = (kinds, selected) => Object.entries(kinds)
      .map(([kind, name]) => option(kind, name, selected)).join('');
    function proposalFields(p, cards, approve, kinds, isSpec) {
      const c = p.card || {}, refs = c.refs || [];
      const linked = cards.refs.map((item) => {
        const selected = refs.some((ref) => ref.id === item.id && ref.rev === item.rev);
        return `<label class="check"><input type="checkbox" name="ref" value="${h(item.id)}" ${selected ? 'checked' : ''}>
          <span>${h(proposalCaption(item))}</span></label>`;
      }).join('');
      const outdated = refs.some((ref) => !cards.refs.some((item) => item.id === ref.id && item.rev === ref.rev));
      const required = Boolean(approve && p.targetId);
      return select('结合目标 · 选择共享卡将写入该卡的新修订', 'targetId',
        proposalTargets(p, cards, isSpec, required), required) +
        '<div data-target-preview class="wrap" aria-live="polite"></div>' +
        '<button type="button" data-retry-target class="secondary mini" hidden>重试加载完整正文</button>' +
        '<div class="cols">' + select(isSpec ? '条目类型' : '知识类型', 'kind', proposalKinds(kinds, c.kind || (isSpec ? 'rule' : 'note'))) +
        field('标题', 'title', c.title, 160, '', 0, true) + '</div>' +
        field(approve ? '结合后的正文' : '正文', 'body', c.body, 32000, '保留适用工况、数值与单位', 5, true) +
        field('适用范围', 'scope', c.scope, 2000, '版本、工况与例外', 2) +
        field('来源', 'source', c.source, 2000, '可共享的证据编号与定位', 2) +
        field('标签，以逗号分隔', 'tags', (c.tags || []).join('，'), 984) +
        (outdated ? note('原引用已变化，请重新核对并勾选有效版本。', true) : '') +
        (linked ? '<details' + (outdated ? ' open' : '') + '><summary>引用已共享的现行依据</summary><div class="sourceList">' +
          linked + '</div></details>' : '') +
        '<label class="check"><input type="checkbox" name="pinned"' + (c.pinned ? ' checked' : '') +
          '><span>作为项目常驻依据</span></label>';
    }
    function proposalDialog(id, decision = '', partition = '') {
      const current = () => room().cardProposals?.find((item) => item.id === id);
      const p = id ? current() : {}, approve = decision === 'approve';
      const expectedLastEventId = p?.lastEventId;
      const check = () => {
        const r = room(), live = id && current();
        if (!id && domains(r).length) return;
        if (live && openProposal(live) && live.lastEventId === expectedLastEventId && live.updatedAt === p?.updatedAt &&
            (decision ? canApproveKnowledge(r) : isProposalUploader(r, live))) return;
        throw Error('提案或职责席位已变化，请重新核对。');
      };
      check();
      const retire = p.op === 'retire';
      const targetCard = pmic && p.targetId && state().cards.find((c) => c.id === p.targetId);
      const subject = retire || !p.card?.kind ? targetCard : p.card;
      let isSpec = pmic && (id ? Boolean(subject && isSpecBaselineCard(subject)) : partition === 'specs');
      const initialPartition = isSpec ? 'specs' : 'memory';
      const cards = proposalCards(p, isSpec);
      const kinds = () => !pmic ? cardKinds : !isSpec ? knowledgeKinds :
        p.card?.kind === 'note' || cards.targets.some((c) => c.kind === 'note')
          ? { ...specEditorKinds, note: '规格备注' } : specEditorKinds;
      const editing = !retire && (!decision || approve);
      let loadedTargetId = '';
      const changed = p.targetId && !(retire ? state().cards : cards.targets).some((c) =>
        c.id === p.targetId && c.rev === p.baseRev && c.shared && c.state === 'active');
      if (changed && approve) throw Error('目标卡已变化，请重新核对新版后再处理。');
      const label = decisionLabel(p, decision) || (id ? '补充细节并重检' : '提报项目知识');
      const prompt = { approve: '审核留言（可选）', needs_detail: '需补充的冲突点、工况或依据', decline: '暂不采纳的原因' };
      const done = { approve: '已批准，项目知识将自动同步给全员。', needs_detail: '已通知上传者补充细节。', decline: '已记录暂不采纳的原因。' };
      const form = modal(label,
        (id ? note(proposalVerbs[p.op] + ' · ' + (p.card?.title || p.targetCode) + ' · ' + p.fromName +
          (p.reason ? ' · ' + p.reason : '')) + proposalAudit(p, false) :
          note('提案和留言将同步给项目成员。请勿填写本机路径或私人信息。')) +
        (changed && editing ? note('原目标卡已变化，请根据当前版本重新选择并核对。', true) : '') +
        (pmic && !id ? select('提报分区', 'partition', option('specs', '项目规格与硬边界', initialPartition) +
          option('memory', '项目模块经验', initialPartition)) : '') +
        (editing ? proposalFields(p, cards, approve, kinds(), isSpec) : '') +
        field(prompt[decision] || (id ? '补充说明' : '提报原因（可选）'), id ? 'note' : 'reason', '', 1000, '', 3, !!id && !approve),
        label, (fd, f) => {
          check();
          const message = fd.get(id ? 'note' : 'reason').trim();
          if (id && !approve && !message) throw Error('请填写具体说明。');
          const command = decision ? { action: 'decideCardProposal', id, decision, note: message }
            : id ? { action: 'supplementCardProposal', id, note: message } : { action: 'proposeCard', reason: message };
          if (expectedLastEventId) command.expectedLastEventId = expectedLastEventId;
          if (editing) {
            const targetId = fd.get('targetId'), refs = fd.getAll('ref');
            if (approve && (targetId !== loadedTargetId || (p.targetId && !targetId)))
              throw Error('请先加载并核对目标卡完整正文。');
            if (refs.includes(targetId)) throw Error('结合目标不能同时作为自身的引用依据。');
            const latest = proposalCards(p, isSpec);
            const version = (key, list) => {
              const item = cards[list].find((c) => c.id === key);
              if (!item || !latest[list].some((c) => c.id === key && c.rev === item.rev))
                throw Error('结合目标或引用版本已变化，请重新核对。');
              return { id: key, rev: item.rev };
            };
            const card = { kind: fd.get('kind'), title: fd.get('title'), body: fd.get('body'),
              scope: fd.get('scope'), source: fd.get('source'), pinned: fd.has('pinned'), refs: refs.map((key) => version(key, 'refs')),
              tags: fd.get('tags').split(/[,，\n；;、]+/u).map((v) => v.trim()).filter(Boolean) };
            if (!Object.hasOwn(kinds(), card.kind)) throw Error('请核对当前分区和条目类型。');
            if (isSpec) {
              const tags = [...new Set(card.tags)];
              if (tags.filter((t) => t !== '规格基线').length > 23)
                throw Error('规格与边界条目最多填写 23 个自定义标签（系统自动保留「规格基线」标记）。');
              card.tags = baselineTags(tags);
            } else if (pmic && ['rule', 'note'].includes(card.kind)) card.tags = reusableTags(card.tags);
            const baseRev = targetId ? version(targetId, 'targets').rev : 0;
            if (approve) {
              command.mergedCard = card;
              if (targetId) Object.assign(command, { mergeTargetId: targetId, mergeTargetRev: baseRev });
            } else {
              const op = !targetId ? 'create' : p.op === 'revise' && targetId === p.targetId ? 'revise' : 'merge';
              Object.assign(command, { card, op, targetId, baseRev });
            }
          }
          return submit(command, done[decision] || ((result) =>
            result.state === 'needs_detail' ? '请根据查重提示补充细节。' : '提案已提交，等待负责人确认。'), f);
        }, editing, id ? { dockable: true, quoteTarget: 'note' } : {});
      if (editing) {
        const selectTarget = form.elements.targetId;
        const preview = form.querySelector('[data-target-preview]');
        const retry = form.querySelector('[data-retry-target]');
        const ready = (id) => {
          if (!approve) return;
          loadedTargetId = id;
          const blocked = id === null;
          form.querySelector('#confirmAction').disabled = blocked;
          selectTarget.setCustomValidity(blocked ? '请先加载并核对目标卡完整正文。' : '');
        };
        let previewSeq = 0;
        const update = async () => {
          const seq = ++previewSeq;
          const target = cards.targets.find((c) => c.id === selectTarget.value);
          ready(selectTarget.value || p.targetId ? null : '');
          retry.hidden = true;
          preview.hidden = !target;
          preview.textContent = '';
          if (!target) return;
          const active = ui.guardUI();
          const selected = () => active() && seq === previewSeq && selectTarget.value === target.id;
          const show = (label, body, scope) => {
            preview.textContent = label + '\n' + body + (scope ? '\n适用范围 · ' + scope : '');
          };
          const summary = target.body ?? target.excerpt ?? '';
          show('正在加载完整正文…', summary, target.scope);
          let latest;
          try {
            const data = await ui.api({ read: 'history', project: project(), id: target.id });
            latest = data.history.at(-1);
            if (typeof latest?.body !== 'string' || !latest.body.trim() || latest.bodyOmitted)
              throw Error('正文不完整');
          } catch {
            if (selected()) {
              show('完整正文加载失败，请重试。', summary, target.scope);
              retry.hidden = false;
            }
            return;
          }
          if (!selected()) return;
          if (latest.id !== target.id || latest.rev !== target.rev ||
              !proposalCards(p, isSpec).targets.some((c) => c.id === target.id && c.rev === target.rev)) {
            preview.textContent = '目标卡已变化，请重新打开并核对新版。';
            return;
          }
          show('请核对原文并在下方填写完整新版。', latest.body, latest.scope ?? target.scope);
          ready(target.id);
        };
        if (pmic && !id) {
          const { partition, kind } = form.elements;
          partition.onchange = () => {
            isSpec = partition.value === 'specs';
            // Keep the user's draft and the original reference revisions when switching partitions.
            cards.targets = proposalCards(p, isSpec).targets;
            selectTarget.innerHTML = proposalTargets(p, cards, isSpec);
            kind.previousElementSibling.textContent = isSpec ? '条目类型' : '知识类型';
            kind.innerHTML = proposalKinds(kinds(), isSpec ? 'rule' : 'note');
            update();
          };
        }
        selectTarget.onchange = update;
        retry.onclick = update;
        update();
      }
    }
    function requestTakeover(domain) {
      const r = room(), member = holder(r, domain);
      if (!member || member.memberId === r.memberId || requested(r, domain)) throw Error('职责席位或接手申请已变化，请核对团队记录。');
      modal('申请接手' + short[domain], note(r.domains[domain] + ' · 当前由 ' + member.name +
        ' 托管。对方同意后，将自动打包交接规范与基线。') + requestNote(), '提交接手申请',
      (fd, f) => submit({ action: 'collabTakeoverRequest', domain, note: fd.get('note') || '' }, '已提交接手申请。', f));
    }
    function decideTakeover(id, decision) {
      const r = room(), t = incomingTakeovers(r).find((item) => item.id === id);
      if (!t) throw Error('申请或职责席位已变化，请核对团队记录。');
      const approve = decision === 'approve';
      if (approve && !confirm('确认将' + r.domains[t.domain] + '移交给' + t.fromName +
        '？移交后你将失去该域的正式修改权限。系统会向团队共享本项目符合条件的现行卡和你负责的已批准基线图纸，范围可能包含其他职责域。')) return;
      return submit({ action: 'collabTakeoverDecide', id: t.id, decision, note: '' }, approve
        ? (res) => '已移交模块，自动打包共享 ' + res.bundledCards + ' 张现行卡、' + res.bundledMaterials + ' 份基线图纸。'
        : '已选择暂不移交。');
    }
    function transition(d, data) {
      const { op } = data;
      if (!d) throw Error('该需求已变化，请刷新后核对。');
      if (op === 'verify' || op === 'reopen') {
        const verifiedMaterial = { id: data.material, rev: Number(data.rev), sha: data.sha };
        const command = { action: 'demand', id: d.id, op, verifiedMaterial };
        const checkDelivery = () => {
          const live = room(), latest = live.demands?.find((item) => item.id === d.id);
          if (!sameDelivery(latest, verifiedMaterial) || !author(live, latest)) throw Error('交接已变化，请核对最新交接后再回验。');
        };
        checkDelivery();
        if (op === 'verify') return submit(command, '回验通过，需求已闭环。');
        return modal(verbs[op] + ' · ' + d.code, field('打回理由', 'note', '', 2000, '', 4, true),
          verbs[op], (fd, f) => {
            checkDelivery();
            return submit({ ...command, note: fd.get('note') }, '协同需求已更新。', f);
          }, false, { dockable: true, quoteTarget: 'note' });
      }
      if (op === 'accept') return submit({ action: 'demand', id: d.id, op }, '已接单，开始修改。');
      let body = '';
      if (op === 'deliver') {
        const prev = d.resolvedMaterial || d.targetMaterial, items = reviews();
        const prior = prev && items.find((m) => m.id === prev.id);
        const handoff = prior?.ownerId && prior.ownerId !== room().memberId;
        const candidates = items.filter((m) => {
          if (!m.isCurrent || m.domain !== d.toDomain || !writable(m)) return false;
          if (!prev) return true;
          if (handoff) return m.id !== prev.id;
          return m.major > prev.major && m.subjectKey === prior?.subjectKey;
        });
        if (!candidates.length) throw Error(handoff
          ? '请先在工程审阅中批准本职责域的新版材料。'
          : '请先在工程审阅中批准同一对象的新版材料。');
        body = select('交接里程碑', 'materialId', candidates.map((m) =>
          option(m.id, m.subject + ' · V' + m.major + (m.shared ? ' · 已共享' : ' · 将同步给团队'))).join('')) +
          note('提交后会同时发布选定的已批准图纸，供发起人对照回验。');
      }
      const drafts = ['comment', 'supplement', 'deliver'].includes(op) ? (sandboxes?.() || [])
        .filter((s) => [d.fromDomain, d.toDomain].includes(s.domain)).map((s) => ({ ...s })) : [];
      if (drafts.length) {
        body += select('附带本机独立验证 / 微调稿（可选，供对方审阅采纳）', 'sandboxId',
          option('', '不附带本机沙盒稿', '') + drafts.map((s) =>
            option(s.id, short[s.domain] + ' · ' + s.title + ' · r' + s.rev)).join(''), false);
      }
      modal(verbs[op] + ' · ' + d.code, body + field(op === 'deliver' ? '交接与修改说明' : '留言与理由', 'note', '', 2000, '', 4, true),
        verbs[op], async (fd, f) => {
          const { sandboxId, ...fields } = Object.fromEntries(fd);
          if (sandboxId) {
            const current = ui.guardUI(), selected = drafts.find((s) => s.id === sandboxId);
            const latest = await ui.api({ read: 'reviews', project: project() });
            if (!current()) return;
            const draft = (latest.sandboxes || []).find((s) => s.id === sandboxId);
            if (!draft?.rev || !draft.sha || !sameVersion(draft, selected) || draft.domain !== selected.domain)
              throw Error('沙盒稿已变化，请重新打开后核对。');
            Object.assign(fields, { sandboxId, sandboxRev: draft.rev, sandboxSha: draft.sha });
          }
          return submit({ action: 'demand', id: d.id, op, ...fields }, '协同需求已更新。', f);
        }, false, { dockable: true, quoteTarget: 'note' });
    }
    function toAI(d) {
      if (!d || !owns(room(), d) || d.state !== 'accepted') throw Error('请先由目标职责域接单。');
      const task = defaultTask();
      task.demandId = d.id;
      if (pmic) task.deliveryTarget = 'analysis';
      const worker = { circuit: 'design', layout: 'layout', architecture: 'architect', verification: 'rd_interface' };
      task.workers = [worker[d.toDomain]];
      const anchorText = d.anchors.map((a) => a.label).join('\n');
      const notes = d.comments.filter((c) => ['supplement', 'reopen'].includes(c.op)).map((c) => c.note);
      task.task = [d.title, '协同需求 ' + d.code + ' · ' + d.fromName, anchorText && '图面定位\n' + anchorText,
        d.body !== d.proposalSketch?.summary && d.body,
        d.proposalSketch && '随单推演示意 · ' + d.proposalSketch.title + '\n' + d.proposalSketch.summary,
        notes.length && '补充与回验意见\n' + notes.join('\n'), d.acceptance && '回验条件\n' + d.acceptance]
        .filter(Boolean).join('\n');
      task.accept = d.acceptance;
      task.budget = Math.max(task.budget || 0, task.task.length > 4500 ? 12000 : 8000);
      const basis = d.resolvedMaterial || d.targetMaterial || d.sourceMaterial;
      if (basis) task.basis = referenceKey({ ...basis, state: 'approved' });
      if (!startFlow(task)) return;
      const input = $('flowForm').elements.task;
      if (input.value.length > input.maxLength) {
        input.focus();
        toast('需求已完整带入，超出 ' + (input.value.length - input.maxLength) + ' 字，请精简后再预览。');
      } else toast('已带入需求和定位。请核对派工范围，尚未调用模型。');
    }
    async function action(k, key, b) {
      const r = room(), demand = r.demands?.find((d) => d.id === key);
      switch (k) {
        case 'teamHost': return host();
        case 'teamRebind': return host(true);
        case 'teamRetarget': return retarget(r);
        case 'teamLeave': return leave(r);
        case 'teamJoin': return join();
        case 'teamInvite': return invite();
        case 'teamCopy': {
          const code = $('teamCode')?.value;
          if (!code) return expireInvite(b);
          await navigator.clipboard.writeText(code);
          if (!b.disabled) b.textContent = '已复制';
          return;
        }
        case 'teamSeat': {
          const { op, domain } = b.dataset;
          if (op === 'remove') {
            if (!confirm('移除当前无职责席位的成员' + (r.members.find((x) => x.memberId === key)?.name || '') + '？')) return;
            return submit({ action: 'collabSeat', op: 'remove', domain: '', memberId: key }, '已移除成员。');
          }
          if (confirm((op === 'release' ? '释放' : '分配') + r.domains[domain] + '？释放最后一个职责域将移除此成员。'))
            return submit({ action: 'collabSeat', op, domain, memberId: key }, '席位已更新。');
          return;
        }
        case 'teamSync': return submit({ action: 'collabSync' }, '已请求同步。');
        case 'teamPause': return submit({ action: 'collabPause' }, '连接已暂停，本地操作会保留。');
        case 'teamFilter': filter = key; return render();
        case 'teamTakeoverReq': return requestTakeover(key);
        case 'teamTakeoverDecide': return decideTakeover(key, b.dataset.decision);
        case 'teamProposalNew': return proposalDialog('', '', key);
        case 'teamProposalSupplement': return proposalDialog(key);
        case 'teamProposalDecide': return proposalDialog(key, b.dataset.decision);
        case 'teamProposalFocus':
        case 'teamTakeoverFocus':
        case 'teamFocus':
          filter = 'all'; nav('team');
          $(key)?.scrollIntoView({ block: 'center' });
          return;
        case 'teamNew': return ask();
        case 'teamCoSync': {
          const draft = key && (sandboxes() || []).find((s) => s.id === key);
          if (key && !draft) throw Error('未找到沙盒稿，请刷新后再试。');
          return coSync(draft || null);
        }
        case 'teamSketch':
        case 'teamAdoptSketch': {
          if (!demand?.proposalSketch) throw Error('当前需求未附带推演示意稿。');
          const pid = project(), current = ui.guardUI();
          const sketch = await ui.api({ read: 'demandSketch', project: pid, id: key });
          if (!current()) return;
          let latest = room().demands?.find((d) => d.id === key);
          if (!latest?.proposalSketch || (latest.proposalSketch.id && latest.proposalSketch.id !== sketch.id) ||
              (latest.proposalSketch.domain || latest.toDomain) !== (sketch.domain || latest.toDomain))
            throw Error('随单示意稿已变化，请核对最新需求。');
          if (k === 'teamSketch') return ui.openSketch(sketch, { ...latest, fromDomain: sketch.fromDomain || latest.fromDomain });
          if (!canAdoptSketch(room(), latest)) throw Error('请核对需求状态和示意稿所属职责域，仅该域负责人可以采纳。');
          if (sketch.domain && sketch.domain === latest.fromDomain) {
            // A reply for the requester must not inherit the recipient's delivery as its baseline.
            const base = sketch.baseHash && reviews().find((m) => m.domain === sketch.domain && m.sha === sketch.baseHash);
            if (base || latest.resolvedMaterial || latest.targetMaterial)
              latest = { ...latest, resolvedMaterial: null, targetMaterial: base ? pin(base) : null };
          }
          return ui.adoptSketch({ ...sketch, domain: sketch.domain || latest.toDomain }, latest);
        }
        case 'teamCommand': return transition(demand, b.dataset);
        case 'teamAI': return toAI(demand);
        case 'teamDrawing':
          if (!demand?.targetMaterial?.id) throw Error('需求的目标图纸已变化，请刷新后核对。');
          return openReview(demand.targetMaterial.id, demand, demand.anchors?.[Number(b.dataset.idx || 0)]);
        case 'teamResult':
          if (!demand?.resolvedMaterial?.id) throw Error('需求的交接图纸已变化，请刷新后核对。');
          return openReview(demand.resolvedMaterial.id, demand);
        case 'teamCard': {
          const rev = Number(b.dataset.rev);
          const card = ui.cardAtRevision(key, rev);
          if (card.library === 'personal' || card.shared || card.state !== 'active' || card.stale || !domains(r).length)
            throw Error('知识卡状态或职责席位已变化，请重新核对后再共享。');
          return submit({ action: 'shareCard', id: key, rev }, '现行依据及其后续版本已加入团队共享。');
        }
        case 'teamPublish': {
          const m = reviews().find((v) => v.id === key);
          if (!m) throw Error('待交接图纸已变化，请刷新后核对。');
          return submit({ action: 'shareMaterial', id: key, rev: m.rev, sha: m.sha }, '里程碑已交接给团队。');
        }
      }
    }
    function reviewActions(m, demand, anchor) {
      if (!m) throw Error('图纸已变化，请刷新后核对。');
      const r = room();
      const readOnly = Boolean(r.enabled && !writable(m));
      const result = { anchor, domainLabel: short[m.domain], canShare: r.enabled && !readOnly, readOnly };
      // The host may own the delivery and also cover a vacant requester seat.
      if (r.enabled && demand?.state === 'delivered' && demand.resolvedMaterial?.id === m.id && author(r, demand)) {
        const verifiedMaterial = { id: m.id, rev: m.rev, sha: m.sha };
        result.verification = demand;
        result.verificationCurrent = () => {
          const live = room(), latest = live.demands?.find((d) => d.id === demand.id);
          return live.enabled && sameDelivery(latest, verifiedMaterial) && author(live, latest);
        };
        result.verify = async () => {
          if (!result.verificationCurrent()) throw Error('交接已变化，请核对最新交接后再回验。');
          const current = ui.guardUI();
          await mutation({ action: 'demand', id: demand.id, op: 'verify', verifiedMaterial });
          if (!current()) return;
          filter = 'all';
          nav('team', { reviewHandled: true });
          if (await refresh(project(), true)) toast('回验通过，需求已闭环。');
        };
      }
      if (!readOnly) return result;
      const from = domains(r);
      result.fromDomains = from.map((id) => ({ id, label: r.domains[id] }));
      if (m.shared && m.state === 'approved' && from.length && !from.includes(m.domain) && hasHolder(r, m.domain)) {
        result.ask = async (fields, rid) => {
          const current = ui.guardUI();
          const created = await mutation({ action: 'createDemand', demand: {
            ...fields, toDomain: m.domain, targetMaterial: pin(m),
          } }, rid);
          if (!current()) return;
          filter = 'all';
          nav('team', { reviewHandled: true });
          if (await refresh(project(), true)) toast(created.code + ' 已提交。');
        };
      }
      return result;
    }
    return Object.freeze({ page, action, badge, connection, history, domains, owner, pending, pendingCount, incomingTakeovers, attention, cancelInvite,
      canApproveKnowledge, isProposalUploader, pendingKnowledge, keyringWarning,
      cardFlag, writable, canCoSync, coSync, reviewActions, domainLabel: (k) => short[k], reset: () => { filter = 'all'; } });
  };
})();
