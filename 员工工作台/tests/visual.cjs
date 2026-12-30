const path = require('node:path'),
  assert = require('node:assert/strict'),
  fs = require('node:fs');
let pw;
try {
  pw = require('playwright');
} catch {
  pw = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}
const [url, mode, dir] = process.argv.slice(2);
const grant = process.env.AW_VISUAL_TICKET;
delete process.env.AW_VISUAL_TICKET;
async function openDesk(p) {
  if (!grant) return p.goto(url);
  try {
    await p.goto(url + '/entry#' + grant, { waitUntil: 'commit' });
    await p.waitForURL(url + '/');
  } catch {
    throw Error('隔离工作台测试会话未成功进入。');
  }
}

async function checkPackets(main, errors) {
  // A fresh tab shares only the test browser's already-authenticated context.
  // All mutations and card readbacks below are intercepted, even on regression.
  const p = await main.context().newPage();
  p.setDefaultTimeout(6500);
  p.on('pageerror', (err) => errors.push(err.message));
  const workers = await main.evaluate(async () => (await (await fetch('/api/feed?after=')).json()).workers);
  assert(workers.some((w) => w.id === 'rd_floorplan'));
  const { createHash } = require('node:crypto');
  const hash = (s) => createHash('sha256').update(s).digest('hex');
  const signed = (data) => {
    const normalized = JSON.stringify(data, (_, x) => x && typeof x === 'object' && !Array.isArray(x)
      ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, x[k]])) : x);
    return { ...data, sha: hash(normalized) };
  };
  const packet = {
    schema:'aw.department.task.v1', domain:'a'.repeat(32), id:18, rev:3, worker:'layout', dept:'版图',
    workerName:'主岗甲', workerRev:2, role:'核对', brief:'仅限合成场景',
    title:'部门接口核对', goal:'合成字段 "id": [] 和 { "id": 3 }', accept:'核对版本',
    boundary:'只在本部核对', topic:null, round:null, sourceSeq:null, version:'', stamp:'',
  };
  const team = signed({ ...packet, collaborators:[{rev:3,id:'rd_floorplan'},{rev:7,id:'rd_interconnect'}] });
  const original = JSON.stringify(team);
  const stamp = '2026-12-25T14:00:00+08:00';
  const roles = ['layout', 'rd_floorplan','rd_interconnect','layout','layout'];
  const card = (n,phase,state,deps) => ({
    id:'W-00'+n,rev:4,group:'W-001',project:'fixture',title:'协作流程 '+n,worker:roles[n-1],
    created:stamp,updated:stamp,started:stamp,live:'',source:'',phase,state,mode:'normal',
    resultVersion:state === 'waiting' ? 0 : 1,attempts:1,collaborate:true,deps,
  });
  const tasks = [
    card(1,'plan','done',[]),card(2,'work','done',['W-001']),card(3,'work','done',['W-001']),
    { ...card(4,'check','review',['W-002','W-003']),open_findings:true,summaryPaused:true },
    card(5,'summary','waiting',['W-002','W-003','W-004']),
  ];
  const summary = tasks.at(-1), check = tasks.at(-2);
  const body = '合成汇总 · 仅用于按钮检查';
  const result = {schema:'aw.department.result.v1',id:team.id,rev:team.rev,sha:team.sha,
    job:summary.id,jobVersion:1,result:body,resultSHA:hash(body)};
  const sent = [];
  let serial=1,downloads=0;
  p.on('download', () => downloads++);
  await p.route('**/api/**', async (route) => {
    const req=route.request(), u=new URL(req.url());
    const send = (json) => route.fulfill({json});
    if(req.method()==='POST' && u.pathname==='/api/action'){
      sent.push(req.postDataJSON());
      return send({ok:true,ids:[]});
    }
    if(req.method()!=='GET') return route.abort();
    if(u.pathname==='/api/feed'){
      const headers={'X-AW-Token':'isolated-packet'};
      if(u.searchParams.get('after')==='test.'+serial) return route.fulfill({status:204,headers});
      return route.fulfill({headers,json:{full:true,cursor:'test.'+serial,version:serial,workers,tasks,enabled:true}});
    }
    if(u.pathname==='/api/engineering') return send({jobs:[],connection:'unknown'});
    if(u.pathname==='/api/task'){
      const row=tasks.find((card)=>card.id===u.searchParams.get('id'));
      if(!row) return route.abort();
      return send({...row,goal:'合成任务',accept:'验收范围',scope:[],
        collaborationScope:['layout','rd_floorplan','rd_interconnect'],packet:[1,5].includes(+row.id.slice(2))?team:undefined,
        pendingFixes:row.open_findings?{'W-002':'请补充逐端依据'}:{},
        history:row.resultVersion?[{kind:'result',text:row.phase==='summary'?body:'合成内容',version:1,at:stamp,by:'测试'}]:[]});
    }
    if(u.pathname==='/api/result') return send(result);
    return route.abort();
  });
  const ok=p.locator('#ok'), checkbox=p.locator('#confirm input[name=checked]');
  const close=async()=>p.locator('#confirm [data-close]').last().click();
  const fromFile=(raw)=>p.evaluate((text)=>window.openStaffImport(new File([text],'packet.json',{type:'application/json'})),raw);
  const open=async (id)=>{
    await p.locator('#homeBtn').click();
    await p.locator('#jobs .job[data-task="'+id+'"]').click();
    await p.locator('#paper .doc').waitFor();
  };
  const submit=async()=>{
    await ok.click();
    await p.locator('#modal[open]').waitFor({state:'hidden'});
  };
  try {
    await p.goto(url);
    await p.locator('#importPacket:enabled').waitFor();
    await p.locator('#importPacket').click();
    await p.setInputFiles('#pktFile',{name:'legacy.json',mimeType:'application/json',
      buffer:Buffer.from(JSON.stringify(signed(packet)))});
    await checkbox.waitFor();
    assert(await p.locator('#pktTeam').isHidden());
    assert(await ok.isDisabled());
    await checkbox.check();
    await submit();
    assert.equal(sent[0].action,'import');
    assert(!sent[0].collaborate && !sent[0].scope);
    for(const [bad,reason] of [
      [original.replace('{"rev":3','{"\\u0072ev":3,"rev":3'),/重复/],
      [original.replace('{"schema"', '{"id":18,"schema"'),/重复/],
      [original.replace('"rev":7','"rev":8'),/SHA-256/],
      [original.replace('rd_interconnect','design'),/同部门/],
    ]){
      await fromFile(bad);
      assert.match(await p.locator('#modalError').innerText(),reason);
      assert(await ok.isDisabled());
      await close();
    }
    await fromFile(original);
    const choice=p.locator('#pktCollaborate');
    await choice.waitFor();
    assert.equal(sent.length,1);
    assert(!(await choice.isChecked()) && !(await checkbox.isChecked()) && await ok.isDisabled());
    assert.match(await p.locator('#pktRoster').innerText(),/rd_floorplan/);
    await checkbox.check();
    await choice.check();
    assert(!(await checkbox.isChecked()) && await ok.isDisabled());
    assert.match(await p.locator('#pktCost').innerText(),/5 次.*8 次/);
    for(const width of [390,320,1280]){
      await p.setViewportSize({width,height:790});
      assert(await p.locator('#modal').evaluate((el)=>el.scrollWidth<=el.clientWidth+1));
    }
    await checkbox.check();
    await submit();
    assert.equal(sent[1].collaborate,true);
    assert.deepEqual(sent[1].scope,['layout','rd_floorplan','rd_interconnect']);
    assert.deepEqual(sent[1].packet,team);
    await open('W-001');
    assert.equal(await p.locator('[data-action=exportPacket]').count(),0);
    await open('W-004');
    assert.equal(await p.locator('[data-action=approve]').count(),0);
    assert.match(await p.locator('.pktFindings').innerText(),/汇总已暂停/);
    await p.locator('[data-action="fixAuthor-W-002"]').click();
    assert.equal(await p.locator('#confirm textarea').inputValue(),'请补充逐端依据');
    await submit();
    assert.equal(sent[2].action,'return');
    assert.equal(sent[2].id,'W-002');
    await p.locator('[data-action=continueSummary]').click();
    assert.match(await p.locator('#fee').innerText(),/额外调用 1 次/);
    await close();
    assert.equal(sent.length,3);
    await p.locator('[data-action=continueSummary]').click();
    await submit();
    assert.equal(sent[3].action,'continueSummary');
    assert.equal(sent[3].confirmed,true);
    assert.equal(sent[3].id,'W-004');
    Object.assign(check,{state:'done',summaryPaused:false,rev:5});
    Object.assign(summary,{state:'review',open_findings:true,rev:5,resultVersion:1});
    serial++;
    await p.locator('#refresh').click();
    await open('W-005');
    assert.equal(await p.locator('[data-action=exportPacket]').count(),0);
    assert.equal(await p.locator('[data-action=approve]').count(),0);
    Object.assign(summary,{state:'done',open_findings:false,rev:6});
    serial++;
    await p.locator('#refresh').click();
    const exportBtn=p.locator('[data-action=exportPacket]');
    await p.evaluate(()=>{
      window.returnCalls=[];
      window.AWReturnPreview=(out,t)=>{window.returnCalls.push([out.job,t.rev]);};
      delete window.AWPreviewReady;
    });
    await exportBtn.click();
    await checkbox.waitFor();
    assert.equal(await p.locator('#pktReturnPreview').count(),0);
    await close();
    await p.evaluate(()=>{window.AWPreviewReady=()=>true;});
    await exportBtn.click();
    const preview=p.locator('#pktReturnPreview');
    await preview.waitFor();
    assert(await preview.isDisabled());
    await checkbox.check();
    await p.evaluate(()=>{window.AWPreviewReady=()=>false;});
    await preview.click();
    assert.match(await p.locator('#modalError').innerText(),/会话已变化/);
    assert.deepEqual(await p.evaluate(()=>window.returnCalls),[]);
    await p.evaluate(()=>{window.AWPreviewReady=()=>true;});
    await preview.click();
    await p.locator('#modal[open]').waitFor({state:'hidden'});
    assert.deepEqual(await p.evaluate(()=>window.returnCalls),[['W-005',6]]);
    assert.equal(downloads,0);
    await exportBtn.click();
    await preview.waitFor();
    await checkbox.check();
    const [file]=await Promise.all([p.waitForEvent('download'),submit()]);
    assert.deepEqual(JSON.parse(fs.readFileSync(await file.path(),'utf8')),result);
    assert.equal(downloads,1);
    assert.equal(sent.length,4);
  } finally {
    await p.close();
  }
}

async function checkArchive(p, snap, fit) {
  const requests = [];
  const capture = (r) => {
    if (new URL(r.url()).pathname === '/api/archive') requests.push(r);
  };
  p.on('request', capture);
  const archive = p.locator('[data-action=archive]');
  const viewport = p.viewportSize();
  for (const width of [390, 320]) {
    await p.setViewportSize({ width, height: 765 });
    await fit();
    await archive.click();
    const modal = p.locator('#modal[open]');
    await modal.waitFor();
    assert.equal(await modal.locator('.archiveScope li').count(), 5);
    assert.match(await modal.innerText(), /未自动脱敏/);
    assert(await modal.evaluate((m) => m.scrollWidth <= m.clientWidth + 1));
    assert(await modal.locator('#ok').evaluate((button) => button.clientHeight < 55));
    await snap('archive-' + width);
    await p.getByRole('button', { name: '取消', exact: true }).click();
    await modal.waitFor({ state: 'hidden' });
  }
  assert.equal(requests.length, 0);
  await p.setViewportSize(viewport);
  await archive.click();
  await snap('archive');
  const [zip] = await Promise.all([p.waitForEvent('download'), p.locator('#ok').click()]);
  p.off('request', capture);
  assert.equal(requests.length, 1);
  const req = requests[0];
  assert.equal(req.method(), 'GET');
  assert(!!(await req.headerValue('x-aw-token')));
  const query = new URL(req.url()).searchParams;
  const feed = await p.evaluate(async () => (await fetch('/api/feed?after=')).json());
  const expected = feed.tasks.map((t) => t.id + ':' + t.rev).sort();
  assert.deepEqual(expected.map((s) => s.split(':')[0]), ['W-001','W-002','W-003','W-004','W-005']);
  assert.equal(query.get('group'), expected.join(','));
  assert.equal(query.get('id'), 'W-005');
  assert.equal(query.get('rev'), expected.at(-1).split(':')[1]);
  assert.equal(zip.suggestedFilename(), 'AW-W-005-r' + query.get('rev') + '.zip');
  const raw = fs.readFileSync(await zip.path());
  assert.equal(raw.readUInt32LE(0), 0x04034b50);
  for (const name of ['index.json', 'README.txt', 'SHA256SUMS.txt', ...feed.tasks.map((t) => 'tasks/' + t.id + '/')])
    assert(raw.includes(name));
}

async function checkEngineeringLink(browser, errors) {
  // Only synthetic responses in this page, including an empty business task feed.
  const p = await browser.newPage({ viewport: {width: 1440, height: 900} });
  p.on('pageerror', (x) => errors.push(x.message));
  p.setDefaultTimeout(4200);
  const job = (state, fields = {}) => ({
    id: 'fixture', state, source: 'submitted', kind: 'rc', evidence: 'none', reconciled: false, ...fields,
  });
  let jobs = [job('running')], down = false;
  const reads = [], unexpected = [];
  await p.route('**/api/**', (route) => {
    const r = route.request(), u = new URL(r.url());
    if (r.method() === 'GET' && u.pathname === '/api/feed')
      return route.fulfill({
        headers: {'X-AW-Token': 'fixture'},
        json: {full: true, cursor: 'empty', workers: [], tasks: [], enabled: true},
      });
    if (r.method() === 'GET' && u.pathname === '/api/engineering' && u.search === '?summary=1') {
      reads.push(u.search);
      return down ? route.abort('failed') : route.fulfill({json: {jobs, connection: 'unknown'}});
    }
    unexpected.push(r.method() + ' ' + u.pathname);
    return route.abort('failed');
  });
  await p.addInitScript(() => {
    const fetch = window.fetch.bind(window);
    window.fetch = (url, init) => {
      if (window.stallSummary && url === '/api/engineering?summary=1') {
        window.pendingSummary = init.signal;
        return new Promise((_, reject) => init.signal.addEventListener('abort', () => reject(init.signal.reason)));
      }
      return fetch(url, init);
    };
    window.testVisibility = (hidden) => {
      Object.defineProperty(document, 'hidden', {configurable: true, value: hidden});
      document.dispatchEvent(new Event('visibilitychange'));
    };
  });
  const state = (value) => p.locator('#engineeringLink[data-job="' + value + '"]').waitFor();
  const visibility = (hidden) => p.evaluate((v) => window.testVisibility(v), hidden);
  const cycle = async (updates, expected) => {
    jobs = updates;
    await visibility(true);
    await visibility(false);
    await state(expected);
  };
  try {
    await p.clock.install();
    await p.goto(url);
    await state('running');
    await p.locator('.hubNode').first().waitFor();
    const link = p.locator('#engineeringLink');
    assert.equal(await link.getAttribute('href'), '/engineering');
    assert.match(await link.innerText(), /IC261 工程/);
    assert.match(await link.getAttribute('title'), /RC 仿真/);
    assert.equal(await p.locator('#engineeringBadge').innerText(), '执行中');
    const counts = await p.locator('#officeCount').innerText();
    assert.match(counts, /0 执行/);
    await p.locator('#project').evaluate((sel) => sel.add(new Option('超长项目名'.repeat(12))));
    for (const width of [1500, 1024, 981, 931, 811, 721, 720, 441, 440, 390, 320]) {
      await p.setViewportSize({width, height: 790});
      assert(await p.evaluate(() => {
        const header = document.querySelector('.mast');
        const elements = [...header.querySelectorAll('.tools > *')].filter((el) => el.offsetWidth);
        const boxes = elements.map((el) => el.getBoundingClientRect());
        return document.documentElement.scrollWidth <= innerWidth + 1 &&
          boxes.every((a, i) => a.left >= 0 && a.right <= innerWidth + 1 &&
            boxes.slice(i + 1).every((b) => a.right <= b.left + 1 || b.right <= a.left + 1 ||
              a.bottom <= b.top + 1 || b.bottom <= a.top + 1)) &&
          document.getElementById('project').clientWidth >= 70;
      }), '工程入口与其他控件重叠或超宽，宽度 ' + width);
    }
    assert.equal(reads.length, 1);
    await visibility(true);
    await p.clock.fastForward(16000);
    assert.equal(reads.length, 1);
    jobs = [job('queued')];
    await visibility(false);
    await state('queued');
    jobs = [job('unknown')];
    await p.clock.fastForward(9800);
    await state('unknown');
    await cycle([job('unknown', {reconciled: true}), job('blocked')], 'idle');
    await cycle([job('blocked')], 'blocked');
    await cycle([job('running', {evidence: 'fixture'}), job('unknown', {source: 'verified_import'})], 'idle');
    await cycle([job('running')], 'running');
    down = true;
    await cycle([], 'idle');
    assert.match(await link.getAttribute('title'), /暂不可用/);
    assert.equal(await p.locator('#engineeringBadge').isVisible(), false);
    assert.equal(await p.locator('#officeCount').innerText(), counts);
    assert.equal(await p.locator('body.desk-offline').count(), 0);
    assert.match(await p.locator('#pulse').textContent(), /已连接/);
    down = false;
    await cycle([job('running')], 'running');
    await p.evaluate(() => { window.stallSummary = true; });
    await p.clock.fastForward(9800);
    assert.equal(await p.evaluate(() => window.pendingSummary.aborted), false);
    await visibility(true);
    assert.equal(await p.evaluate(() => window.pendingSummary.aborted), true);
    await visibility(false);
    await p.clock.fastForward(4000);
    await state('idle');
    assert.match(await link.getAttribute('title'), /暂不可用/);
    await visibility(true);
    await p.waitForLoadState('networkidle');
    assert.deepEqual(unexpected, []);
  } finally {
    await p.close();
  }
}

async function checkDisconnectAndConflict(b, errors) {
  // Fault injection uses a separate page. Browser network errors here are expected.
  const p = await b.newPage();
  await p.setViewportSize({width: 1440, height: 920});
  p.setDefaultTimeout(4200);
  p.on('pageerror', (x) => errors.push(x.message));
  let down = true, downloads = 0;
  p.on('download', () => downloads++);
  await p.route('**/api/feed?*', (r) => down ? r.abort('failed') : r.continue());
  await p.addInitScript(() => {
    window.transitions = [];
    window.addEventListener('desk-connection', () =>
      window.transitions.push(document.body.classList.contains('desk-offline')));
  });
  try {
    await p.goto(url);
    await p.locator('.desk-offline #notice').waitFor();
    assert.doesNotMatch(await p.locator('#notice').innerText(), /上次同步/);
    down = false;
    await p.locator('#refresh').click();
    await p.locator('#jobs .job[data-task="W-005"]').click();
    const archive = p.locator('[data-action=archive]');
    await archive.waitFor();
    down = true;
    await p.locator('#refresh').click();
    await p.locator('.desk-offline #notice').waitFor();
    assert.match(await p.locator('#notice').innerText(), /未连接.*上次同步.*\d+:\d+:\d+/);
    assert(await archive.isDisabled());
    assert(await p.locator('#paper .doc').isVisible());
    await Promise.all([
      p.waitForEvent('requestfailed', { predicate: (r) => new URL(r.url()).pathname === '/api/feed' }),
      p.locator('#refresh').click(),
    ]);
    down = false;
    await p.locator('#refresh').click();
    await p.locator('[data-action=archive]:enabled').waitFor();
    assert.deepEqual(await p.evaluate(() => window.transitions), [false, true, false]);
    await p.route('**/api/archive?*', (r) => r.fulfill({
      status: 409, json: {error: '组内版本已变化，请重新确认归档范围。'},
    }));
    await archive.click();
    await p.locator('#ok').click();
    await p.locator('#modalError').waitFor();
    assert.match(await p.locator('#modalError').innerText(), /组内版本已变化/);
    assert(await p.locator('#ok').isEnabled());
    assert.equal(downloads, 0);
  } finally {
    await p.close();
  }
}

(async () => {
  const b = await pw.chromium.launch({
    channel: process.env.BROWSER_CHANNEL || 'chrome',
    headless: true,
  });
  const errors = [],
    report = { browser: b.version(), mode };
  try {
    if (mode === 'ui' || mode === 'engineering') {
      await checkEngineeringLink(b, errors);
      assert.deepEqual(errors, []);
      report.engineering = 'summary GET only, status isolation, pause, recovery, compact header';
      if (mode === 'engineering') {
        console.log(JSON.stringify(report));
        return;
      }
    }
    const session = await b.newContext({ viewport: { width: 1500, height: 960 }, acceptDownloads: true });
    const p = await session.newPage();
    p.setDefaultTimeout(4200);
    p.on('pageerror', (x) => errors.push(x.message));
    p.on('console', (x) => {
      if (x.type() === 'error' && !x.text().includes('favicon') && !x.text().includes('404'))
        errors.push(x.text());
    });
    const snap = async (name) => {
      await p.waitForTimeout(140);
      await p.screenshot({ path: path.join(dir, mode + '-' + name + '.png') });
    };
    const button = (name) => p.getByRole('button', { name, exact: true }).first();
    const fit = async () =>
      assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    try {
      await openDesk(p);
      await p.waitForSelector('.hubNode');
      assert.equal(await p.locator('.hubNode').count(), 7);
      if (mode === 'packet' || mode === 'ui') {
        await checkPackets(p, errors);
        assert.deepEqual(errors, []);
        report.packet = 'single, team, revs, duplicates, review hold, return and guarded preview';
        if (mode === 'packet') {
          console.log(JSON.stringify(report));
          return;
        }
      }
      await snap('home');
      await fit();
      if (mode === 'many') {
        assert.equal(await p.locator('#jobs .job').count(), 45);
        await p.locator('.loadMore').click();
        assert.equal(await p.locator('#jobs .job').count(), 90);
        await p.fill('#search', 'W-755');
        await p.waitForTimeout(360);
        assert.equal(await p.locator('#jobs .job').count(), 1);
        await p.locator('#jobs .job').first().click();
        await p.locator('#paper .doc').waitFor();
        report.queue = '1000 cards, 45 initial, 90 expanded, 1 filtered';
      } else {
        if (mode === 'ui') {
          const n = await p.locator('.edgeTask').count();
          if (n > 0) {
            const first = await p.locator('.edgeText').innerText();
            await p.locator('.edgeArrow').last().click();
            assert.notEqual(first, await p.locator('.edgeText').innerText());
            await p.locator('.edgeTask').last().click();
            await p.locator('#paper .doc').waitFor();
            await p.locator('#taskHead [data-go=home]').click();
          }
        }
        await p.locator('.hubNode.rd').click();
        assert.equal(await p.locator('.departmentTile').count(), 3);
        assert.equal(await p.locator('#office').isVisible(), false);
        await snap('rd');
        await p.locator('.departmentTile[data-dept="版图设计部"]').click();
        await p.locator('#office').waitFor();
        await snap('layout');
        await fit();
        await p.locator('#office').focus();
        await p.keyboard.press('ArrowRight');
        await p.keyboard.press('Enter');
        await p.locator('.personBox').waitFor();
        await snap('worker');
        await p.locator('#homeBtn').click();
        await p.locator('.hubNode').first().waitFor();
        if (mode === 'ui') {
          await p.locator('#jobs .job[data-task="W-005"]').click();
          await p.locator('#note').fill('保留意见');
          await p.waitForTimeout(2500);
          assert.equal(await p.locator('#note').inputValue(), '保留意见');
          await button('通过').click();
          await p.locator('#ok').click();
          await button('基于成果派工').waitFor();
          const [download] = await Promise.all([p.waitForEvent('download'), button('交接单').click()]);
          assert(fs.readFileSync(await download.path(), 'utf8').includes('保留意见'));
          await checkArchive(p, snap, fit);
          await checkDisconnectAndConflict(p.context(), errors);
          report.archive = 'cancel, guarded ZIP with five revisions, 409 conflict';
          report.connection = 'initial failure, offline snapshot, reconnect without a revision change';
          await p.locator('#homeBtn').click();
          await p.locator('.motionToggle').click();
          await p.locator('.playing').waitFor();
          await p.locator('.motionToggle').click();
          await p.locator('#sendBetween').click();
          await p.selectOption('[name=ref]','W-005');
          await p.selectOption('[name=toCenter]','产品中心');
          await p.selectOption('[name=recipient]','product');
          await p.fill('#modal [name=goal]','复核沟通范围');
          await p.locator('#ok').click();
          await p.locator('#jobs [data-task="W-006"]').first().waitFor();
          await p.locator('#jobs [data-task="W-006"]').first().click();
          await p.locator('#paper .doc').waitFor({timeout:7000});
          assert((await p.locator('#paper').innerText()).includes('W-005')||await p.locator('#paper [data-task="W-005"]').count()===1);
          report.transfer='management to product, same project, explicit confirmation';

          await p.locator('#homeBtn').click();
        }
        for (const [w, h] of [
          [1280, 720],
          [1024, 768],
          [860, 900],
          [721, 850],
          [390, 844],
          [320, 765],
        ]) {
          await p.setViewportSize({ width: w, height: h });
          await p.waitForTimeout(100);
          await fit();
          await snap('w' + w);
          await p.locator('.hubNode.tech').click();
          await p.locator('.departmentTile').first().click();
          await p.locator('#office').waitFor();
          await fit();
          await p.locator('#crumbs [data-center=""]').click();
        }
        report.widths = [1500, 1280, 1024, 860, 721, 390, 320];
      }
      assert.deepEqual(errors, []);
    } catch (x) {
      await snap('error');
      console.error(errors);
      throw x;
    }
    console.log(JSON.stringify(report));
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
