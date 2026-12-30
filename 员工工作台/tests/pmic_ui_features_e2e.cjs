'use strict';
// Run with node pmic_ui_features_e2e.cjs in the integrated PMIC tree.
// Each scenario uses an isolated temporary desktop and synthetic data.
const lifecycleKeys = ['home', 'specs', 'arch', 'review', 'flow', 'memory'];
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { stat } = require('node:fs/promises');
const path = require('node:path');
const readline = require('node:readline');
const { pathToFileURL } = require('node:url');
const { chromium } = require(require.resolve('playwright', { paths: [__dirname, path.dirname(process.execPath)] }));
const python = process.env.AW_TEST_PYTHON || path.join(process.env.LOCALAPPDATA, 'Programs', 'Python', 'Python312', 'python.exe');
const chrome = path.join(process.env.ProgramFiles, 'Google', 'Chrome', 'Application', 'chrome.exe');
const fixture = `
import sys, json, os, tempfile
from pathlib import Path
from unittest.mock import patch
from core_fixture import fixture
with tempfile.TemporaryDirectory(prefix="aw-ui-user-") as home, patch.dict(
    os.environ, {"USERPROFILE": home, "HOME": home}
), fixture() as (srv, desk, calls):
    assert srv.server_port not in (8743, 18743, 18745, 18746)
    srv.pmic_only = True
    def blocked(*args, **kwargs):
        calls.append("unexpected model call")
        raise AssertionError("model call")
    srv.core()._advisory_json = blocked
    if sys.argv[1] == "batch":
        # Exercise the real batch APIs without an optional model profile.
        # Any attempt to invoke an advisory or executor still fails the fixture.
        srv.core()._advisory_profile = lambda *args: None
    if sys.argv[1] == "analysis":
        # Only the executor is synthetic. Let the service validate and record the tool turn.
        srv.core()._advisory_profile = lambda *args: None
        installed = Path(home) / ".claude" / "skills" / "sample-local" / "SKILL.md"
        installed.parent.mkdir(parents=True)
        installed.write_text("---\\nname: sample-local\\ndescription: 本机隔离示例\\n---\\n核对电压范围。", encoding="utf-8")
        deliver = desk.execute
        def execute(prompt, progress, stop, schema):
            packet = json.loads(prompt.split("工作包 JSON\\n", 1)[1])
            turn = packet["本轮步骤"]
            if packet["phase"] == "work" and turn["step"] == 1 and "use_skill" in turn["allowed"]:
                command = dict(action="use_skill", skill_name="load-step", skill_ref="")
                return dict(text=json.dumps(command), proof="synthetic-only", engine="offline")
            return deliver(prompt, progress, stop, schema)
        desk.execute = execute
    config = dict(origin=srv.origin, ticket=srv.access.issue(), home=str(desk.root.parent))
    if sys.argv[1] == "architecture":
        # Replay the same unfiltered historical rows in the browser and SQLite tests.
        from test_pmic_architecture_and_cards import V1_FALLBACK, TPS62088
        config["topologies"] = dict(v1=V1_FALLBACK, v2=TPS62088)
    print(json.dumps(config), flush=True)
    sys.stdin.read()
    if sys.argv[1] == "analysis":
        assert [c["phase"] for c in calls] == ["work", "check"] and len(desk.rows) == 2
    else:
        assert not calls and not desk.rows
`;

const projectName = 'PMIC 隔离合成测试';
const lesson = {
  title: '负载阶跃恢复判据', body: '记录负载阶跃后输出重新进入稳态误差带的时刻。',
  scope: '额定输入，室温', source: '合成试验记录 A', tags: '负载阶跃',
};
const extra = '另列误差带宽度与采样间隔。';
const files = ['template_geometry.json', 'template_waveform.csv', 'virtuoso_export.il',
  'virtuoso_to_aw.py', 'spectre_to_aw_csv.py'];
const source = {
  libCellView: 'pmic_lib / buck_core / layout', designPath: '/ic/proj/pmic/cds/buck_core',
  wavePath: 'D:\\sim\\load_step.csv', simCondition: 'Spectre tran · TT 27°C VIN=5V', verifyHint: '人工保留的复核提示',
  geometryFile: 'buck.json', waveFile: 'load_step.csv',
};
const geometry = {
  schema: 'aw.design.geometry.v1', title: '合成版图', unit: 'µm',
  layout: { bbox: [0, 0, 60, 40], shapes: [
    { id: 'm1', type: 'rect', bbox: [5, 9, 46, 20], net: 'IN', layer: 'M1', purpose: 'drawing' },
  ] },
  sourceMeta: { libCellView: source.libCellView, designPath: source.designPath,
    wavePath: '不应覆盖 localSource', verifyHint: '不应覆盖人工输入' },
  localSource: { wavePath: source.wavePath, simCondition: source.simCondition, unknown: '应丢弃' },
};

async function withDesk(browser, test, { startAtWelcome = false, analysis = false, architecture = false, batch = false } = {}) {
  const scenario = analysis ? 'analysis' : architecture ? 'architecture' : batch ? 'batch' : 'isolated';
  const child = spawn(python, ['-B', '-X', 'utf8', '-c', fixture, scenario], {
    cwd: __dirname, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', GEMINI_API_KEY: '', GOOGLE_API_KEY: '' },
  });
  const exit = once(child, 'close');
  let ctx, page, ticket, failure;
  try {
    const lines = readline.createInterface({ input: child.stdout });
    const [line] = await Promise.race([once(lines, 'line'), exit.then(() => { throw Error('隔离服务启动失败'); })]);
    const cfg = JSON.parse(line), { origin, home } = cfg;
    ticket = cfg.ticket;
    assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
    assert(![8743, 18743, 18745, 18746].includes(Number(new URL(origin).port)));
    const offlineFile = path.join(home, 'local-review.html'), offlineURL = pathToFileURL(offlineFile).href;
    const errors = [];
    ctx = await browser.newContext({ viewport: { width: 1540, height: 975 }, acceptDownloads: true });
    ctx.setDefaultTimeout(8000);
    ctx.on('page', (tab) => tab.on('pageerror', (error) => errors.push(error.message)));
    await ctx.route('**/*', (route) => {
      const req = route.request(), url = req.url();
      if (url.startsWith(origin + '/api/core') && req.method() === 'POST' &&
          ['ingestDocument', 'planTask', 'simplifyGoal'].includes(req.postDataJSON().action)) {
        errors.push('缺少模拟回执 ' + req.postDataJSON().action);
        return route.abort();
      }
      if (url.startsWith(origin + '/') || url === offlineURL || url.startsWith('blob:' + origin + '/'))
        return route.continue();
      errors.push('非隔离请求');
      return route.abort();
    });
    // Capture clipboard writes without overwriting the engineer's system clipboard.
    await ctx.addInitScript(() => Object.defineProperty(navigator, 'clipboard', {
      value: { async writeText(text) { window.copiedPath = text; } },
    }));
    page = await ctx.newPage();
    const loc = (selector) => page.locator(selector);
    const panel = loc('#panel[open] #panelForm'), field = (name) => panel.locator('[name=' + name + ']');
    const nav = (key) => loc('#nav [data-key=' + key + ']').click();
    const review = (key) => loc('#reviewPage [data-review=' + key + ']');
    const post = async (action, button = loc('#confirmAction')) => {
      const [response] = await Promise.all([
        page.waitForResponse((res) => new URL(res.url()).pathname === '/api/core' &&
          res.request().method() === 'POST' && res.request().postDataJSON().action === action),
        typeof button === 'function' ? button() : button.click(),
      ]);
      const data = await response.json(), sent = response.request().postDataJSON();
      const valid = action === 'preview' ? Array.isArray(data.steps) && Array.isArray(data.blockers) : data.ok;
      assert(response.ok() && valid, action + ' ' + response.status() + ' ' + (data.error || ''));
      if (!['analyzeKnowledge', 'preview'].includes(action)) assert(sent.requestId);
      return { sent, data };
    };
    await page.goto(origin + '/entry#' + ticket);
    await loc('#firstProject').waitFor();
    assert.equal(await loc('#firstProject button').count(), 1);
    assert.equal(await loc('#firstProject + .subtext').innerText(),
      '内容保存在本机。直接填写并创建项目不会调用模型；上传规格书 / Datasheet 时将调用模型智能提炼硬边界与规格基线（未配置模型时回退本机提取）。');
    assert.match(await page.title(), /PMIC辅助工作台 V1\.0/);
    let project = '';
    if (!startAtWelcome) {
      await loc('#firstProject [name=name]').fill(projectName);
      await loc('#firstProject [name=goal]').fill('只使用合成数据核对知识与图纸审阅交互。');
      // Try to open settings while the first create request is still outstanding.
      await page.evaluate(() => document.addEventListener('submit', (event) => {
        if (event.target.matches('#firstProject[data-busy]')) document.querySelector('#routing').click();
      }, { once: true }));
      project = (await post('project', loc('#firstProject button'))).data.id;
      await loc('#captureText').waitFor();
      assert(!await loc('#panel').isVisible());
    }
    const read = (read, id, pid = project) => page.evaluate(async (params) =>
      (await fetch('/api/core?' + new URLSearchParams(params))).json(), { read, project: pid, ...(id ? { id } : {}) });
    await test({ page, ctx, loc, nav, panel, field, post, read, review, project, offlineFile, offlineURL, topologies: cfg.topologies });
    assert.deepEqual(errors, []);
  } catch (e) {
    failure = e;
    if (ticket) e.message = e.message.replaceAll(ticket, '[redacted]');
    const line = e.stack?.match(/pmic_ui_features_e2e\.cjs:(\d+):/);
    e.message = (test.name || 'PMIC') + (line ? ' L' + line[1] : '') + ' · ' + e.message;
    throw e;
  } finally {
    if (analysis) await page?.unrouteAll({ behavior: 'wait' });
    await ctx?.close();
    child.stdin.end();
    const [status] = await exit;
    // A failed UI assertion can precede dispatch. Preserve its location if the job count also fails.
    if (failure && status !== 0) failure.message += '（隔离服务另以 ' + status + ' 退出）';
    else assert.equal(status, 0, '临时服务失败或触发外部调用');
  }
}

function docUploader(page) {
  // Gate only the parser response. Project creation, revision, capture and reads use the real fixture.
  const command = /\/api\/core\??$/, pending = new Map();
  const ready = page.route(command, async (route) => {
    const data = route.request().postDataJSON();
    if (data?.action !== 'ingestDocument' || !pending.has(data.fileName)) return route.fallback();
    const { held, json } = pending.get(data.fileName);
    pending.delete(data.fileName);
    const error = await held;
    await route.fulfill(error ? { status: 400, json: { error } } : { json });
  });
  return async (form, stem, target = 'project', overrides = {}) => {
    await ready;
    const fileName = overrides.fileName || stem + '.txt', title = '输入电压范围 · ' + stem, goalDraft = stem + ' 合成目标 VIN ≤ 5 V';
    const json = {
      ok: true, fileName, source: 'ai', suggestedProjectName: '模型建议名', goalDraft,
      candidateCards: [{ kind: 'target', title, body: 'VIN ≤ 5 V', source: fileName, tags: ['文档导入'] }],
      ...overrides,
    };
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    pending.set(fileName, { held, json });
    const [request] = await Promise.all([
      page.waitForRequest(command),
      form.locator(target === 'task_spec' ? '#planDocInput' : '[data-doc-upload=' + target + ']').setInputFiles({
        name: fileName, mimeType: fileName.endsWith('.pdf') ? 'application/pdf' : 'text/plain', buffer: Buffer.from(goalDraft),
      }),
    ]);
    assert.equal(request.postDataJSON().action, 'ingestDocument');
    assert.equal(await form.getAttribute('data-ingesting'), '1');
    await form.locator('.doc-ingest-live .doc-progress-bar').waitFor();
    return { request, release, title, goalDraft, fileName };
  };
}

async function approverMerge(ui) {
  const { page, loc, nav, panel, field, post, read } = ui;
  await nav('memory');
  const k = await seedCard(ui), m = await seedCard(ui, true);
  // Simulate an approver's seat without opening a team room. Local revisions still use the fixture.
  const snapshot = await read('state', ''), target = snapshot.cards.find((card) => card.id === k);
  assert(!target.shared);
  const spec = { ...target, id: 'local-spec', code: 'K002', kind: 'rule', title: '输出耐压', tags: ['规格基线'] };
  const me = { memberId: 'approver', domains: ['architecture'] };
  const collab = { ...snapshot.collab, enabled: true, isHost: true, memberId: me.memberId, me, members: [me],
    conflicts: [], demands: [], takeovers: [], cardProposals: [], history: [] };
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: {
    ...snapshot, cards: [...snapshot.cards, spec], collab,
  } }));
  await loc('[data-do=refresh]').click();
  await loc('#teamBadge').filter({ hasText: '团队项目 · 1 人' }).waitFor();
  const command = /\/api\/core\??$/, share = panel.locator('#cardShare [name=shared]');
  async function apply(card, tags) {
    await page.route(command, (route) => route.fulfill({ json: {
      ok: true, source: 'ai', verdict: 'merge', suggestedKind: card.kind, suggestedLibrary: 'project',
      combined: { targetId: card.id, targetRev: card.rev, targetCode: card.code, title: card.title,
        body: card === spec ? '输出耐压不得超过 6 V，复核峰值。' : lesson.body + extra,
        scope: lesson.scope, tags, summary: '补充合成工况' },
    } }), { times: 1 });
    await post('analyzeKnowledge', loc('#auditCardBtn'));
    await panel.locator('[data-do=applyAuditMerge]').click();
    assert(!await field('active').isChecked());
    await field('active').check();
    assert(await share.isVisible() && await share.isEnabled() && !await share.isChecked());
    assert.doesNotMatch(await panel.locator('#cardShare').innerText(), /结合升版后将同步给团队/);
  }
  await openMem(loc('#tiles [data-card="' + m + '"]'));
  await loc('#tiles [data-card="' + m + '"] [data-do=promoteCard]').click();
  await assertDraftConversion(ui);
  await apply(target, [lesson.tags]);
  await panel.locator('details > summary').first().click();
  await panel.locator('[name=ref][value="' + m + '"]').check();
  const { sent } = await post('revise');
  assert.deepEqual([sent.id, sent.rev, sent.state, sent.refs], [k, 1, 'active', [{ id: m, rev: 1 }]]);
  assert(!sent.shared && !sent.autoShareRefs);
  await loc('#toast').filter({ hasText: '已结合至 K001' }).waitFor();
  const latest = (await read('history', k)).history.at(-1);
  assert.equal(latest.rev, 2);
  assert(!latest.shared);

  // A full AI tag set must leave space for the reserved baseline tag. Intercept explicit sharing.
  await nav('specs');
  await loc('[data-do=newSpecCard]').click();
  await field('body').fill('输出耐压不得超过 6 V');
  const tags = Array.from({ length: 24 }, (_, i) => '条件' + i);
  await apply(spec, tags);
  assert.equal(await field('tags').inputValue(), tags.slice(0, 23).join('，'));
  await share.check();
  await page.route(command, (route) => route.fulfill({ json: { ok: true } }), { times: 1 });
  const published = (await post('revise')).sent;
  assert.deepEqual([published.id, published.shared, published.tags], [spec.id, true, ['规格基线', ...tags.slice(0, 23)]]);
  console.log('PASS 模拟负责人融合保留本机私有引用，明确勾选才共享，规格融合预留基线标签');
}

async function documentRecovery({ page, loc, panel, field, post, read, nav }) {
  await page.evaluate(() => Object.defineProperty(AbortSignal, 'any', { value: undefined }));
  const upload = docUploader(page), welcome = loc('#firstProject'), name = welcome.locator('[name=name]');
  const first = await upload(welcome, 'A', 'project', { fileName: 'A.pdf' });
  assert.equal(await name.inputValue(), 'A');
  const aborted = page.waitForEvent('requestfailed', (req) => req === first.request);
  await welcome.locator('[data-doc-cancel]').click();
  first.release();
  assert.match((await aborted).failure().errorText, /ABORTED/);
  assert.equal(await name.inputValue(), '');
  assert.equal(await name.getAttribute('data-auto-stem'), null);
  assert.match(await name.locator('..').locator('.aw-count').innerText(), /当前 0 /);

  // Leave the first project committed while the foreground cannot load its reviews.
  const reviews = '**/api/core?read=reviews*', writes = [];
  await page.route(reviews, (route) => route.fulfill({ status: 503, json: { error: '合成审阅清单延迟' } }));
  page.on('request', (req) => {
    if (req.method() !== 'POST' || new URL(req.url()).pathname !== '/api/core') return;
    const data = req.postDataJSON();
    if (['goal', 'batchCaptureDrafts'].includes(data.action)) writes.push(data);
  });
  const candidateCards = Array.from({ length: 25 }, (_, i) => ({
    kind: 'target', title: '合成指标 ' + i, body: 'VIN ≤ 5 V，测试点 ' + i, tags: ['文档导入'],
  }));
  const second = await upload(welcome, 'B', 'project', { fileName: 'B.pdf', candidateCards });
  assert.equal(await name.inputValue(), 'B');
  const { sent, data: { id } } = await post('project', welcome.locator('[type=submit]'));
  assert.equal(sent.name, 'B');
  assert.match(sent.goal, /^正在从《B\.pdf》后台提炼长期目标/);
  await loc('#alert').filter({ hasText: '合成审阅清单延迟' }).waitFor();
  await loc('#firstProject:not([data-busy])').waitFor();
  assert.deepEqual(await welcome.evaluate((form) => [
    form.elements.name.value, form.elements.goal.value, form.querySelector('.doc-ingest-preview').childElementCount,
    ['rid', 'unsaved', 'ingesting'].some((key) => key in form.dataset), window.__awHasDraft(),
  ]), ['', '', 0, false, true]);
  await loc('.doc-bg-status').filter({ hasText: '为「B」提炼《B.pdf》' }).waitFor();
  second.release();
  await page.waitForFunction(() => !window.__awHasDraft());
  assert.deepEqual(writes.map((d) => [d.action, d.projectId, d.cards?.length]),
    [['goal', id, undefined], ['batchCaptureDrafts', id, 24], ['batchCaptureDrafts', id, 1]]);
  assert(writes.slice(1).every((d) => d.origin === 'worker'));
  assert(writes.every((d) => d.requestId) && new Set(writes.map((d) => d.requestId)).size === 3);
  const after = await read('state', '', id);
  assert.deepEqual([after.project.name, after.project.goal, after.project.rev, after.cards.length], ['B', second.goalDraft, 2, 25]);
  assert(after.cards.every((c) => c.state === 'draft' && !c.stale));
  await page.unroute(reviews);
  await loc('[data-do=refresh]').click();
  await loc('#captureText').waitFor();
  assert.equal(await loc('#project').inputValue(), id);
  console.log('PASS 无 AbortSignal.any 时取消 A.pdf 后零等待创建 B，首轮审阅读取失败仍按 24+1 条导入并恢复');

  const full = '核'.repeat(12000);
  await loc('#goalChip').click();
  await field('goal').fill(full);
  await field('reason').fill('合成字数上限');
  await post('goal');
  await loc('#goalChip').filter({ hasText: '目标 R3' }).click();
  const extraDoc = await upload(panel, '补充指标', 'goal', { goalDraft: full });
  extraDoc.release();
  await field('ingestCard').waitFor();
  assert.equal(await field('goal').inputValue(), full);
  writes.length = 0;
  await page.route(/\/api\/core\??$/, (route) => route.fulfill({ status: 503, json: { error: '合成批次写入失败' } }), { times: 1 });
  await loc('#confirmAction').click();
  await loc('#panelError').filter({ hasText: '合成批次写入失败' }).waitFor();
  assert(await field('ingestCard').isChecked());
  await post('batchCaptureDrafts');
  await panel.waitFor({ state: 'hidden' });
  assert.deepEqual(writes.map((d) => d.action), ['batchCaptureDrafts', 'batchCaptureDrafts']);
  assert.equal(writes[0].requestId, writes[1].requestId);
  const saved = await read('state', '', id);
  assert.deepEqual([saved.project.rev, saved.cards.length], [3, 26]);

  await loc('.project-picker [data-do=project]').click();
  const failed = await upload(panel, '待补目标');
  const pending = await post('project');
  await loc('#specTiles').waitFor();
  await loc('#project').selectOption(id);
  await loc('#captureText').waitFor();
  failed.release('合成解析失败');
  const warning = loc('.doc-bg-status.attn').filter({ hasText: '合成解析失败' });
  await warning.getByRole('button', { name: '修订项目目标' }).click();
  await panel.locator('h2').filter({ hasText: '修订项目目标 · R1' }).waitFor();
  assert.equal(await loc('#project').inputValue(), pending.data.id);
  assert.equal(await field('goal').inputValue(), pending.sent.goal);
  await panel.locator('.actions [data-do=close]').click();
  await warning.getByRole('button', { name: '关闭导入提醒' }).click();
  assert.equal(await warning.count(), 0);
  console.log('PASS 12000 字原目标只导入待核条目，失败提醒可跨项目打开原目标并关闭');

  await loc('.project-picker [data-do=project]').click();
  const empty = await upload(panel, '仅目标', 'project', { candidateCards: [], checkNotes: ['复核输入电压'] });
  await post('project');
  const heading = loc('#content .page-heading [data-do=goal]');
  await heading.filter({ hasText: '修订项目目标 · R1' }).click();
  await field('goal').fill('保留尚未提交的手写目标');
  await field('reason').fill('补充测试工况');
  empty.release();
  await heading.filter({ hasText: '修订项目目标 · R2' }).waitFor();
  await loc('#toast').filter({ hasText: '未提取到结构化规格卡，已更新目标草稿，请核对原件（含 1 条核对提示）' }).waitFor();
  await loc('#confirmAction').click();
  await loc('#panelError').filter({ hasText: '项目目标已在后台更新至 R2' }).waitFor();
  assert.equal(await field('goal').inputValue(), '保留尚未提交的手写目标');
  page.once('dialog', (dialog) => dialog.accept());
  await panel.locator('.actions [data-do=close]').click();
  console.log('PASS 空规格提示包含核对数，后台更新同步标题并保留旧版编辑内容');

  await loc('[data-do=importDocCards]').click();
  const detached = await upload(panel, '后台取消', 'cards');
  await panel.locator('[data-doc-bg=cards]').click();
  await nav('flow');
  const flow = loc('#flowForm');
  for (const key of ['flow', 'tags']) {
    const doc = await upload(flow, '任务输入', 'task_spec', { suggestedFlow: 'design', suggestedTags: ['自动标签'] });
    if (key === 'flow') await flow.locator('[name=flow][value=technical]').check();
    else await flow.locator('[name=tags]').fill('手写标签');
    doc.release();
    await flow.locator('[data-doc-error]').filter({ hasText: '已保留你的修改' }).waitFor();
    assert(await flow.locator('[name=flow][value=technical]').isChecked());
  }
  assert.equal(await flow.locator('[name=tags]').inputValue(), '手写标签');
  const attached = await upload(flow, '表单取消', 'task_spec');
  const cancellations = [attached, detached].map((doc) => page.waitForEvent('requestfailed', (req) => req === doc.request));
  await page.evaluate(() => window.dispatchEvent(new Event('aw-locked')));
  attached.release();
  detached.release();
  for (const req of await Promise.all(cancellations)) assert.match(req.failure().errorText, /ABORTED/);
  assert.equal(await loc('.doc-bg-status, [data-ingesting]').count(), 0);
  assert(!await page.evaluate(() => window.__awHasDraft()));
  console.log('PASS 任务流程和标签手改保留，显式锁定取消表单与后台上传');
}

async function documentUploads({ page, loc, panel, field, post, read }) {
  const upload = docUploader(page);
  const state = (pid) => read('state', '', pid);
  const immediate = '立即创建项目（后台自动导入规格）';
  const writes = [];
  page.on('request', (req) => {
    if (req.method() === 'POST' && new URL(req.url()).pathname === '/api/core') {
      const { action, projectId } = req.postDataJSON();
      if (action === 'goal' || action === 'batchCaptureDrafts') writes.push([action, projectId]);
    }
  });

  async function createNow(form, stem) {
    const doc = await upload(form, stem);
    const name = form.locator('[name=name]'), submit = form.locator('[type=submit]');
    if (form === panel) await name.fill('PRM');
    else {
      assert.equal(await name.inputValue(), stem);
      await name.fill(''); // Empty required name and goal must not block immediate creation.
    }
    assert.equal(await submit.innerText(), immediate);
    assert(await submit.isEnabled());
    const { sent, data: { id } } = await post('project', submit);
    assert.equal(sent.name, form === panel ? 'PRM' : stem);
    assert.equal(sent.goal, '正在从《' + doc.fileName + '》后台提炼长期目标、硬边界与电气规格基线（待核对）…');
    await form.waitFor({ state: 'hidden' });
    await page.waitForFunction((id) => document.querySelector('#project').value === id &&
      document.querySelector('#specTiles'), id);
    await loc('.doc-bg-status').filter({ hasText: doc.fileName }).waitFor();
    assert.equal(await loc('[data-ingesting]').count(), 0);
    assert.equal(await loc('#firstProject, #panelForm[data-unsaved], #panelForm[data-rid]').count(), 0);
    assert(await page.evaluate(() => window.__awHasDraft()));
    const initial = await state(id);
    assert.deepEqual([initial.project.rev, initial.project.goal, initial.cards.length], [1, sent.goal, 0]);
    assert.equal(await loc('#specsTopBand [data-do=simplifyGoal]').count(), 0, '后台提炼占位目标不能一键精简');
    assert.equal(await loc('#specsTopBand [data-do=goal]').innerText(), 'R1 · 修订');
    const lookup = loc('#specLookup');
    await lookup.fill('输入电压');
    await lookup.evaluate((input) => input.setSelectionRange(2, 2));
    doc.release();
    await loc('#specTiles [data-card]').filter({ hasText: doc.title }).waitFor();
    assert.deepEqual(await lookup.evaluate((input) => [input === document.activeElement, input.value, input.selectionStart]),
      [true, '输入电压', 2]);
    const after = await state(id);
    assert.deepEqual([after.project.rev, after.project.goal], [2, doc.goalDraft]);
    assert.deepEqual(after.cards.map((c) => [c.title, c.state, c.stale]), [[doc.title, 'draft', false]]);
    assert.deepEqual(writes.splice(0), [['goal', id], ['batchCaptureDrafts', id]]);
    return id;
  }

  const first = await createNow(loc('#firstProject'), '首个项目');
  await loc('.project-picker [data-do=project]').click();
  const duplicate = await upload(panel, '首个项目');
  await loc('#confirmAction').click();
  await loc('#panelError').filter({ hasText: '项目名已存在' }).waitFor();
  assert.equal(await field('goal').inputValue(), '');
  assert.equal(await panel.getAttribute('data-ingesting'), '1');
  duplicate.release();
  await field('ingestCard').waitFor();
  assert.equal(await field('name').inputValue(), '模型建议名');
  assert.equal(await field('goal').inputValue(), duplicate.goalDraft);
  await field('name').fill('');
  await field('goal').fill('');
  const doc = await upload(panel, '规格原文');
  assert.equal(await field('name').inputValue(), '规格原文');
  await field('name').fill('PRM');
  await panel.locator('[name=projectType][value=team]').check();
  await field('goal').fill('工程师目标');
  await field('goal').evaluate((input) => input.setSelectionRange(3, 3));
  doc.release();
  await field('ingestCard').waitFor();
  assert.equal(await field('name').inputValue(), 'PRM');
  assert(await panel.locator('[name=projectType][value=team]').isChecked());
  assert.equal(await field('goal').inputValue(), '工程师目标\n\n' + doc.goalDraft);
  assert.equal(await field('goal').evaluate((input) => input.selectionStart), 3);
  assert((await panel.locator('.doc-candidates').innerText()).includes(doc.title));
  assert.equal(await panel.locator('[data-doc-error]').count(), 0);
  await field('ingestCard').uncheck();
  const slow = await upload(panel, '慢响应');
  await page.keyboard.press('Escape');
  const failed = page.waitForEvent('requestfailed', (req) => req === slow.request);
  await panel.locator('[data-doc-cancel]').click();
  await panel.getByText('已取消本次文档提炼，你填写的内容已保留。', { exact: false }).waitFor();
  slow.release();
  assert.match((await failed).failure().errorText, /ABORTED/);
  assert(!await field('ingestCard').isChecked());
  assert.equal(await field('name').inputValue(), 'PRM');
  assert.equal(await field('goal').inputValue(), '工程师目标\n\n' + doc.goalDraft);
  assert.equal(await panel.getAttribute('data-ingesting'), null);
  assert.equal(await loc('#confirmAction').innerText(), '创建项目');
  assert(await loc('#confirmAction').isEnabled());
  assert(await panel.locator('[data-doc-upload=project]').isEnabled());
  console.log('PASS 提炼时保留 PRM、项目类型和手写目标，取消中断请求并恢复上次勾选状态');

  await panel.locator('[name=projectType][value=personal]').check();
  await field('goal').fill('');
  const second = await createNow(panel, '第二个项目');
  console.log('PASS 欢迎页和弹窗均可在提炼回执前建项，先修订目标再导入待核规格，保留检索光标');

  await loc('[data-do=importDocCards]').click();
  const reason = '模型结果未通过校验，已改用本机规则。';
  const fallback = await upload(panel, '本机规则', 'cards', { source: 'template', aiFallbackReason: reason });
  fallback.release();
  await panel.locator('.doc-ingest-preview .cardline + .hint.attn').filter({ hasText: reason }).waitFor();
  const cards = await upload(panel, '追加规格', 'cards');
  await panel.locator('[data-doc-bg=cards]').click();
  await panel.waitFor({ state: 'hidden' });
  await loc('#project').selectOption(first);
  await loc('#captureText').waitFor();
  const captured = page.waitForResponse((res) => res.request().method() === 'POST' &&
    res.request().postDataJSON().action === 'batchCaptureDrafts');
  cards.release();
  assert((await captured).ok());
  assert.deepEqual(writes, [['batchCaptureDrafts', second]]);
  assert.equal((await state(first)).cards.length, 1);
  const saved = (await state(second)).cards.find((c) => c.title === cards.title);
  assert(saved && saved.state === 'draft' && !saved.stale);
  assert.equal(await loc('#project').inputValue(), first);
  console.log('PASS 本机回退原因醒目，后台提炼在切换项目后仍只导入原项目');

  await loc('.project-picker [data-do=project]').click();
  const edited = await upload(panel, '人工换版');
  const { data: { id } } = await post('project');
  await loc('#specTiles').waitFor();
  await loc('#goalChip').click();
  await field('goal').fill('人工修订 VIN ≤ 4 V');
  await field('reason').fill('人工核对原件');
  await post('goal');
  await panel.waitFor({ state: 'hidden' });
  edited.release();
  await loc('#specTiles [data-card]').filter({ hasText: edited.title }).waitFor();
  const updated = await state(id);
  assert.deepEqual([updated.project.rev, updated.project.goal], [2, '人工修订 VIN ≤ 4 V']);
  assert.deepEqual(updated.cards.map((c) => [c.state, c.stale]), [['draft', false]]);
  console.log('PASS 重名建项失败后仍可预览提炼结果，后台导入保留工程师先行修订的目标');

  for (const [name, goalDraft] of [['过长提炼', '目标'.repeat(6001)], ['纯参数表', '']]) {
    await loc('.project-picker [data-do=project]').click();
    const doc = await upload(panel, name, 'project', { goalDraft });
    const created = await post('project');
    await panel.waitFor({ state: 'hidden' });
    await loc('#specTiles').waitFor();
    doc.release();
    await loc('#specTiles [data-card]').filter({ hasText: doc.title }).waitFor();
    const result = await state(created.data.id);
    assert.deepEqual(result.cards.map((c) => [c.title, c.state]), [[doc.title, 'draft']]);
    if (goalDraft) {
      assert.deepEqual([result.project.rev, result.project.goal], [2, goalDraft.slice(0, 12000)]);
    } else {
      assert.deepEqual([result.project.rev, result.project.goal], [1, created.sent.goal]);
      const warning = loc('.doc-bg-status.attn[role=alert]').filter({ hasText: '未提取到目标草稿' });
      await warning.locator('[data-do=repairDocGoal]').waitFor();
      assert.match(await warning.innerText(), /已存入 1 条待核规格/);
    }
  }
  console.log('PASS 后台目标限制 12000 字，纯参数表缺少目标时仍保存待核卡并提示修订');
}

const knowledgeKinds = ['lesson', 'counterexample', 'rule', 'decision', 'evidence', 'note'];
async function importWarnings({ page, loc, panel, field, post, nav, project, read }) {
  const upload = docUploader(page), create = loc('.project-picker [data-do=project]');
  const dialogs = [];
  page.on('dialog', async (dialog) => { dialogs.push(dialog.message()); await dialog.accept(); });
  for (const cancel of [true, false]) {
    await create.click();
    const doc = await upload(panel, cancel ? '主动取消' : '无效文件');
    if (cancel) await panel.locator('[data-doc-cancel]').click();
    doc.release(cancel ? undefined : '合成拒绝');
    await panel.locator('[data-doc-error]').filter({ hasText: cancel ? '已取消' : '合成拒绝' }).waitFor();
    assert.deepEqual(await panel.evaluate((f) => [f.elements.name.value, f.elements.goal.value,
      'autoStem' in f.elements.name.dataset, 'unsaved' in f.dataset]), ['', '', false, false]);
    await panel.locator('.actions [data-do=close]').click();
    await panel.waitFor({ state: 'hidden' });
  }
  assert.deepEqual(dialogs, []);
  console.log('PASS 空白建项取消或拒绝上传后清空自动名称，关闭时不提示放弃编辑');

  await nav('specs');
  await loc('[data-do=importDocCards]').click();
  const cards = await upload(panel, '补导失败', 'cards');
  await panel.locator('[data-doc-bg=cards]').click();
  await nav('home');
  cards.release('合成规格错误');
  const warning = loc('.doc-bg-status.attn[role=alert]').filter({ hasText: '合成规格错误' });
  await warning.waitFor();
  assert.equal(await warning.getAttribute('data-project-id'), project);
  assert.equal(await warning.locator('[data-do=repairDocGoal]').count(), 0);
  await warning.getByRole('button', { name: '前往目标与规格' }).click();
  await loc('#specTiles').waitFor();
  await loc('#goalChip').click();
  await field('goal').fill('手动核实额定输入');
  await field('reason').fill('合成修订');
  await post('goal');
  await warning.waitFor({ state: 'detached' });
  await panel.waitFor({ state: 'hidden' });
  console.log('PASS 单独导入规格失败保留项目提醒，跳转后目标换版清除提醒');

  await create.click();
  await panel.locator('[name=projectType][value=team]').check();
  const teamDoc = await upload(panel, '待整理团队');
  const team = await post('project');
  await loc('#toast').filter({ hasText: '待后台规格目标提炼完成' }).waitFor();
  await loc('#specTiles').waitFor();
  assert(!await panel.isVisible());
  teamDoc.release('团队合成失败');
  const repair = loc('.doc-bg-status.attn').filter({ hasText: '团队合成失败' });
  await repair.locator('[data-do=repairDocGoal]').waitFor();
  assert.equal(await repair.getAttribute('data-project-id'), team.data.id);

  // Force parser failure before the new project can finish its foreground refresh.
  await create.click();
  await field('goal').fill('已有目标');
  const fast = await upload(panel, '早到回执');
  let releaseReviews;
  const held = new Promise((resolve) => { releaseReviews = resolve; });
  await page.route('**/api/core?read=reviews*', async (route) => {
    await held;
    await route.continue();
  }, { times: 1 });
  const early = await post('project');
  const errorToast = loc('#toast').filter({ hasText: '提前返回错误' });
  try {
    await loc('.doc-bg-status[role=status]').filter({ hasText: fast.fileName }).waitFor();
    fast.release('提前返回错误');
    await errorToast.waitFor();
  } finally {
    releaseReviews();
  }
  await page.waitForFunction((id) => document.querySelector('#project').value === id &&
    document.querySelector('#specTiles'), early.data.id);
  assert(await errorToast.isVisible());
  const earlyWarning = loc('.doc-bg-status.attn').filter({ hasText: '提前返回错误' });
  await earlyWarning.locator('[data-do=openDocSpecs]').waitFor();
  await loc('#goalChip').click();
  await field('goal').fill('已有目标，追加手动核实');
  await field('reason').fill('重新核对');
  await post('goal');
  await earlyWarning.waitFor({ state: 'detached' });
  assert(await repair.isVisible());
  console.log('PASS 团队占位目标暂缓开房，早到错误提示保留，跨项目提醒独立清除');

  await panel.waitFor({ state: 'hidden' });
  await loc('[data-do=importDocCards]').click();
  const failed = await upload(panel, '结项前失败规格', 'cards');
  await panel.locator('[data-doc-bg=cards]').click();
  failed.release('本项目提醒');
  await loc('.doc-bg-status.attn').filter({ hasText: '本项目提醒' }).waitFor();
  await loc('[data-do=importDocCards]').click();
  const pending = await upload(panel, '结项前在途规格', 'cards');
  await panel.locator('[data-doc-bg=cards]').click();
  await loc('.doc-bg-status[role=status]').filter({ hasText: pending.fileName }).waitFor();
  await loc('#content [data-do=archiveProject]').click();
  await field('confirmName').fill(early.sent.name);
  const aborted = page.waitForEvent('requestfailed', (req) => req === pending.request);
  await post('archiveAndDeleteProject');
  assert.match((await aborted).failure().errorText, /ABORTED/);
  pending.release('归档后迟到的错误');
  await loc('#nav [data-key=memory][aria-current=page]').waitFor();
  await loc('#libraryFilters [data-key=archive][aria-pressed=true]').waitFor();
  assert.equal(await loc('.doc-bg-status').count(), 1);
  assert(await repair.isVisible());
  assert(!await page.evaluate(() => window.__awHasDraft()));
  console.log('PASS 结项删除中断本项目在途导入并清除旧提醒，迟到回执不再提示');

  // Simulate another tab archiving the warning's project while the original project is selected.
  const remaining = await read('state', '', project);
  remaining.projects = remaining.projects.filter((p) => p.id !== team.data.id);
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: remaining }));
  await loc('[data-do=refresh]').click();
  await loc('#project option[value="' + team.data.id + '"]').waitFor({ state: 'detached' });
  await repair.locator('[data-do=repairDocGoal]').click();
  await loc('#toast').filter({ hasText: '原项目已归档或不存在' }).waitFor();
  assert.equal(await loc('#project').inputValue(), project);
  assert.equal(await loc('.doc-bg-status').count(), 0);
  assert(!await panel.isVisible());
}

async function detachedSession({ page, loc, panel, field, post, read, nav }) {
  const upload = docUploader(page);
  await loc('.project-picker [data-do=project]').click();
  const initialGoal = '手写目标 VIN ≥ 3 V';
  await field('goal').fill(initialGoal);
  const doc = await upload(panel, '续期提炼');
  const { data: { id } } = await post('project');
  await loc('#specTiles').waitFor();
  await nav('flow');
  const task = loc('#flowForm [name=task]'), draft = '保留正在填写的派工条件';
  await task.fill(draft);

  const writes = [], expired = loc('#toast').filter({ hasText: '登录已过期' });
  const renew = () => page.evaluate(() => window.dispatchEvent(new Event('aw-session-renewed')));
  const jobRead = (url) => url.pathname === '/api/core' && url.searchParams.get('read') === 'state' &&
    url.searchParams.get('project') === id && !url.searchParams.has('after');
  let reads = 0;
  await page.route(jobRead, (route) => ++reads === 1
    ? route.fulfill({ status: 401, json: { error: '合成读状态过期' } }) : route.fallback());
  await page.route(/\/api\/core\??$/, async (route) => {
    const payload = route.request().postDataJSON();
    if (!['goal', 'batchCaptureDrafts'].includes(payload?.action)) return route.fallback();
    writes.push(payload);
    if (writes.length === 1) return route.fulfill({ status: 403, json: { error: '合成令牌过期' } });
    return route.fallback();
  });
  await page.evaluate(() => {
    // Let Chrome commit the real batch, then replace only its first acknowledgement.
    const original = window.fetch;
    window.fetch = async (url, opts) => {
      const response = await original(url, opts);
      if (response.ok && opts?.method === 'POST' && JSON.parse(opts.body).action === 'batchCaptureDrafts') {
        window.fetch = original;
        window.batchCommitted = (await response.json()).ok;
        return Response.json({ error: '合成写回执过期' }, { status: 401 });
      }
      return response;
    };
    window.dispatchEvent(new Event('aw-session-expired'));
  });
  await expired.waitFor();
  const parsed = page.waitForResponse((r) => r.request() === doc.request);
  doc.release();
  assert((await parsed).ok());
  assert.equal(reads, 0);
  const denied = page.waitForResponse((r) => jobRead(new URL(r.url())) && r.status() === 401);
  await renew();
  await denied;
  await expired.waitFor();
  assert.equal(writes.length, 0);
  await renew();
  await expired.waitFor();
  assert(await page.evaluate(() => window.batchCommitted));
  await renew();
  await loc('.doc-bg-status').waitFor({ state: 'detached' });
  assert.equal(reads, 2);
  assert.deepEqual(writes.map((d) => d.action), ['goal', 'goal', 'batchCaptureDrafts', 'batchCaptureDrafts']);
  assert(writes.every((d) => d.projectId === id && d.requestId));
  assert.deepEqual(writes[0], writes[1]);
  assert.deepEqual(writes[2], writes[3]);
  assert.notEqual(writes[0].requestId, writes[2].requestId);
  const saved = await read('state', '', id);
  assert.deepEqual([saved.project.rev, saved.project.goal], [2, initialGoal + '\n\n' + doc.goalDraft]);
  assert.deepEqual(saved.cards.map((card) => [card.title, card.state, card.stale]), [[doc.title, 'draft', false]]);
  const goal = loc('#flowDetailPanel .panel-head small');
  assert.equal(await loc('#content .panel-head [data-do=goal]').count(), 0);
  assert.match(await goal.innerText(), /R1/);
  await task.blur();
  await goal.filter({ hasText: 'R2' }).waitFor();
  assert.equal(await task.inputValue(), draft);
  console.log('PASS 提炼跨续期保留有效回执，401 与 403 重试沿用原请求编号，目标追加和草稿仅提交一次，离焦刷新保留派工输入');

  // A poll can also land while the goal editor is covering the flow form.
  await loc('#goalChip').click();
  await field('goal').waitFor();
  const next = { ...saved, version: saved.version + 1, project: { ...saved.project, rev: 3, goal: '另一页核实的目标' } };
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: next }), { times: 1 });
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await loc('#goalChip').filter({ hasText: '目标 R3' }).waitFor();
  assert.match(await goal.innerText(), /R2/);
  assert.equal(await field('goal').inputValue(), saved.project.goal);
  await panel.locator('.actions [data-do=close]').click();
  await goal.filter({ hasText: 'R3' }).waitFor();
  assert.equal(await task.inputValue(), draft);
  console.log('PASS 派工页关闭目标弹窗时刷新延迟显示的目标版本并保留手写内容');
}

const optionValues = (select) => select.evaluate((node) => Array.from(node.options, (o) => o.value));

async function seedCard({ loc, field, post }, personal = false, code = personal ? 'M001' : 'K001') {
  await loc(personal ? '[data-do=newPersonalCard]' : '[data-do=newCard]').click();
  assert.deepEqual(await optionValues(field('kind')), knowledgeKinds);
  assert.equal(await field('kind').inputValue(), 'note');
  await field('kind').selectOption('lesson');
  for (const [key, value] of Object.entries(lesson)) await field(key).fill(value);
  await field('active').check();
  const { data, sent } = await post('capture');
  assert.equal(sent.checkProjectConflict, personal ? undefined : true);
  assert.equal(data.code, code);
  await loc('#tiles [data-card="' + data.id + '"]').waitFor();
  return data.id;
}

async function openIndexCard(card, action) {
  const head = card.locator('.spec-index-head[data-do=' + action + ']');
  if (await head.getAttribute('aria-expanded') === 'false') await head.click();
  await card.locator('.spec-index-body').waitFor();
}
const openSpec = (card) => openIndexCard(card, 'toggleSpecCard');
const openMem = (card) => openIndexCard(card, 'toggleMemCard');

async function activationAndNotes({ page, loc, panel, field, nav, post, read }) {
  await nav('specs');
  for (const body of ['VREF 1.20 V', 'VREF 1.25 V', 'VREF 1.30 V']) {
    await loc('[data-do=newSpecCard]').click();
    await field('kind').selectOption('rule');
    await field('title').fill('参考电压');
    await field('body').fill(body);
    await field('active').check();
    assert(await loc('#cardConflictOverride').isHidden());
    if (body === 'VREF 1.20 V') {
      const first = await post('capture');
      assert.equal(first.sent.checkProjectConflict, true);
      await loc('#specTiles [data-card="' + first.data.id + '"]').waitFor();
      continue;
    }
    const [conflict] = await Promise.all([
      page.waitForResponse((r) => r.request().method() === 'POST' && r.request().postDataJSON().action === 'capture'),
      loc('#confirmAction').click(),
    ]);
    assert.equal(conflict.request().postDataJSON().checkProjectConflict, true);
    assert.equal(conflict.status(), 400);
    await loc('#panelError').filter({ hasText: '与现行 K001 冲突' }).waitFor();
    const confirm = field('confirmConflict');
    assert(await confirm.isVisible() && !await confirm.isChecked());
    if (body === 'VREF 1.30 V') {
      await confirm.check();
      await field('reason').fill('   ');
      await loc('#confirmAction').click();
      await loc('#panelError').filter({ hasText: '确认并存生效须在理由栏写明通道、子模块或适用前提差异。' }).waitFor();
      for (const name of ['title', 'body', 'scope', 'kind']) {
        await confirm.check();
        if (name === 'kind') await field(name).selectOption('target');
        else await field(name).fill((await field(name).inputValue()) + ' ');
        assert(!await confirm.isChecked(), name + ' 编辑后须重新确认');
      }
      await field('kind').selectOption('rule');
      await confirm.check();
      const reason = '1.30 V 仅适用备用通道，原条目对应主通道。';
      await field('reason').fill(reason);
      const active = await post('capture');
      assert.deepEqual([active.sent.confirmConflict, active.sent.reason, active.sent.state], [true, reason, 'active']);
      assert(!Object.hasOwn(active.sent, 'checkProjectConflict'));
      await loc('#specTiles [data-card="' + active.data.id + '"]').waitFor();
      assert.equal((await read('state')).cards.filter((c) => c.state === 'active').length, 2);
      continue;
    }
    assert.equal((await read('state')).cards.length, 1);
    await field('active').uncheck();
    const draft = await post('capture');
    assert.equal(draft.sent.state, 'draft');
    assert(!draft.sent.checkProjectConflict && !draft.sent.confirmConflict);
    await loc('#specTiles [data-card="' + draft.data.id + '"]').waitFor();
  }
  await nav('memory');
  const notes = [];
  for (const personal of [false, true]) {
    await loc(personal ? '[data-do=newPersonalCard]' : '[data-do=newCard]').click();
    await field('body').fill(personal ? '本人待核意见' : '项目待核意见');
    const { sent, data } = await post('capture');
    assert.equal(sent.state, 'draft');
    notes.push(data.id);
    const tile = loc('#tiles [data-card="' + data.id + '"]');
    await openMem(tile);
    assert.equal(await tile.locator('[data-do=distill]').count(), personal ? 0 : 1);
    await tile.locator('[data-do=card]').filter({ hasText: '详情与版本' }).click();
    await panel.locator('[data-do=edit]').waitFor();
    assert.equal(await panel.locator('[data-do=distill]').count(), personal ? 0 : 1);
    await panel.locator('.actions [data-do=close]').click();
  }
  await nav('flow');
  await loc('#flowNotes').waitFor({ state: 'attached' });
  assert.deepEqual(await loc('#flowNotes [name=notes]').evaluateAll((els) => els.map((e) => e.value)), [notes[0]]);
  assert.equal(await loc('#flowForm [data-policy="' + notes[1] + '"]').count(), 0);
  console.log('PASS 规格冲突阻止直接生效，允许待核或写明理由后确认并存，改动须重核；仅项目人工意见可随包带入');
}

async function specDeck({ page, loc, nav, read }) {
  const cockpit = loc('.pmic-lifecycle-strip + .pmic-cockpit-grid');
  for (const selector of ['#cockpitLeft', '#cockpitLeft #moduleCoverageMap', '#cockpitLeft #runMilestones',
    '#agentBoard', '#agentBoard #inbox', '#agentBoard #nextStepRelays']) {
    assert(await cockpit.locator(selector).isVisible(), '缺少主控台区域 ' + selector);
  }
  assert(await cockpit.locator('#liveRunPanel').evaluate((el) => el.hidden));
  assert.equal(await cockpit.locator('#agentBoard [data-do=knowledge]').innerText(), '依据与变更影响');
  assert.equal(await loc('#agentBoard [data-do=newFlow]').innerText(), '＋ 发起 AI 设计 / 复核');
  assert.doesNotMatch((await cockpit.locator('#agentBoard, #runMilestones').allTextContents()).join(''), /查看目标 R/);
  assert.equal(await loc('#inbox .chip.ok#inboxCount').innerText(), '0');
  assert.deepEqual(await loc('#nav .sideCount').evaluateAll((nodes) => nodes.map((n) => [n.parentElement.dataset.key, n.textContent])),
    [['specs', '0'], ['flow', '0'], ['memory', '0']], '无待办、图纸与架构时不应显示空徽标');
  assert.equal(await loc('#inboxRows .cockpit-inbox-calm[role=status]').innerText(), '✓ 当前无阻塞待办，可按下方建议继续推进研发');
  assert.match(await loc('#moduleCoverageMap').innerText(), /待建立系统架构/);
  assert.match(await loc('#runMilestones').innerText(), /尚未发起 AI 研发作业/);
  for (const id of ['moduleCoverageMap', 'nextStepRelays']) assert(await loc('#' + id + ' [data-do=newArchFlow]').isVisible());

  // Historical links still resolve the runs alias into the visible AI 作业 workspace.
  await loc('.bottom-tools [data-key=runs]').evaluate((button) => button.click());
  assert(await loc('#nav [data-key=flow][aria-current]').isVisible());
  assert.equal(await loc('.flow-rail [data-do=flowCompose]').innerText(), '＋ 新建 AI 作业');
  assert.equal(await loc('.flow-rail [data-do=selectFlowRun]').count(), 0);
  assert(await loc('#flowMainCanvas').isVisible());

  // Replay a full batch and then a revision from another window via the real background refresh path.
  await nav('specs');
  const state = { ...await read('state', ''), enabled: false, warning: '合成离线提醒' };
  const cards = Array.from({ length: 24 }, (_, i) => ({
    id: 'deck-' + i, code: 'K' + String(i + 1).padStart(3, '0'), rev: 1, library: 'project',
    kind: ['rule', 'target', 'question', 'note'][i % 4], state: i === 23 ? 'draft' : 'active',
    stale: i >= 4 && i < 9, title: i ? '合成规格 ' + i : '输入电压上限 ' + 'VIN_MAX_'.repeat(16),
    excerpt: '合成边界：VIN 不得超过 5.5 V。', scope: '额定负载，室温', at: Date.now(), tags: ['规格基线', '耐压'],
  }));
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: { ...state, cards } }));
  const poll = async () => {
    state.version++;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
  };
  await poll();
  const band = loc('.specs-top-band'), deck = loc('section.panel.specs-deck-panel #specTiles');
  const tiles = deck.locator('.spec-index-card'), columns = deck.locator('.spec-deck-cols > .spec-deck-col');
  const first = deck.locator('[data-card=deck-0]'), head = first.locator('.spec-index-head[data-do=toggleSpecCard]');
  const all = loc('.specs-deck-panel [data-do=toggleAllSpecs]');
  await head.waitFor();
  assert.equal(await loc('#specFilters [aria-pressed=true]').getAttribute('data-key'), 'all');
  assert.equal(await loc('#specFilters [aria-pressed=false]').count(), 4);
  assert.deepEqual(await band.locator('h2').allTextContents(), ['当前目标', '规格基线概览']);
  assert.equal((await loc('.specs-deck-panel').boundingBox()).width, (await band.boundingBox()).width);
  const overview = await band.locator('.spec-overview').innerText();
  for (const label of ['现行 18', '待核 1', '需复查 5', '硬边界规则 6', '定量电气规格 6', '立项待拍板 6'])
    assert(overview.includes(label), '规格概览缺少 ' + label);
  assert.equal(await band.locator('[data-clamp-key^="attention:card:"]').count(), 4);
  assert.deepEqual(await columns.evaluateAll((cols) => cols.map((col) =>
    Array.from(col.children, (el) => el.dataset.card))), [0, 1].map((parity) =>
    cards.filter((_, i) => i % 2 === parity).map((c) => c.id)));
  assert((await deck.boundingBox()).height <= 470, '24 张收起的规格卡过高');
  assert.equal(await head.locator('.spec-file-no').innerText(), 'K001 · R1');
  const title = head.locator('.spec-index-title');
  assert.equal(await title.textContent(), cards[0].title);
  assert(await title.evaluate((el) => el.scrollWidth > el.clientWidth && getComputedStyle(el).textOverflow === 'ellipsis'));
  async function checkOpen(count) {
    assert.equal(await tiles.count(), cards.length);
    assert.equal(await deck.locator('.spec-index-card.is-open').count(), count);
    assert.equal(await tiles.locator('.spec-index-head[aria-expanded=true]').count(), count);
    assert.equal(await tiles.locator('.spec-index-head[aria-expanded=false]').count(), cards.length - count);
    assert.equal(await tiles.locator('.spec-index-body:visible').count(), count);
    assert.equal(await tiles.locator('.spec-index-body[hidden]').count(), cards.length - count);
  }
  await checkOpen(0);
  const nextTops = () => columns.evaluateAll((cols) => cols.map((col) => col.children[1].offsetTop));
  const [left, right] = await nextTops();
  await head.hover();
  assert.deepEqual(await nextTops(), [left, right], '悬停不应推移卡片');
  const originalHead = await head.elementHandle();
  await head.click();
  assert(await originalHead.evaluate((button) => button.isConnected), '单卡展开应原位更新');
  await checkOpen(1);
  const [expandedLeft, unchangedRight] = await nextTops();
  assert(expandedLeft > left && unchangedRight === right, '展开左列不应推移右列');
  assert(await title.evaluate((el) => el.scrollWidth <= el.clientWidth && el.clientHeight > parseFloat(getComputedStyle(el).lineHeight)));
  assert.deepEqual(await first.locator('.tail .chip').allTextContents(), ['耐压']);
  assert.equal(await first.locator('.spec-index-body [data-do=edit]').innerText(), '修订');
  cards[0].rev++;
  await poll();
  await head.locator('.spec-file-no').filter({ hasText: 'K001 · R2' }).waitFor();
  assert.equal(await head.getAttribute('aria-expanded'), 'true');
  assert(await first.locator('.spec-index-body').isVisible());
  assert.equal(await first.locator('[data-do=retire]').getAttribute('data-rev'), '2');
  await loc('#specCatFilters [data-do=specKindFilter][data-key=target]').click();
  assert.equal(await first.count(), 0);
  await loc('#specCatFilters [data-do=specKindFilter][data-key=""]').click();
  assert.equal(await head.getAttribute('aria-expanded'), 'true');
  await head.click();
  await checkOpen(0);

  for (const expanded of [false, true]) {
    if (expanded) await all.click();
    await checkOpen(expanded ? cards.length : 0);
    assert.equal(await all.innerText(), expanded ? '叠放收起' : '展开全部');
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme });
      await loc('html[data-theme=' + colorScheme + ']').waitFor();
      const contrast = await loc('#specFilters button.sel').evaluate((el) => {
        const luminance = (rgb) => rgb.match(/\d+/g).reduce((sum, value, i) => {
          const x = value / 255;
          return sum + [0.2126, 0.7152, 0.0722][i] * (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
        }, 0);
        const style = getComputedStyle(el);
        const a = luminance(style.borderTopColor), b = luminance(style.backgroundColor);
        return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      });
      assert(contrast >= 3, colorScheme + ' 选中筛选边框对比度 ' + contrast);
      for (const width of [320, 375, 768, 919, 920, 971, 1181, 1440, 1920]) {
        await page.setViewportSize({ width, height: 900 });
        const context = colorScheme + ' ' + width + 'px ' + (expanded ? '展开' : '收起');
        const overflow = await page.evaluate(() => Array.from(document.querySelectorAll(
          'html, #content, .specs-top-band, .specs-top-band .panel, .specs-deck-panel, #specTiles, ' +
          '.spec-index-card, .spec-index-head, .spec-index-body')).filter((el) =>
          el.scrollWidth > el.clientWidth).map((el) => el.id || el.className || el.tagName));
        assert.deepEqual(overflow, [], context + ' 规格页横向溢出 ' + overflow.join(', '));
        const positions = await tiles.evaluateAll((els) => els.map((el) => {
          const { left, top } = el.getBoundingClientRect();
          return { id: el.dataset.card, left, top };
        }));
        assert.equal(new Set(positions.map((p) => p.left)).size, width > 920 ? 2 : 1, context + ' 规格列数错误');
        if (width <= 920) assert.deepEqual(positions.sort((a, b) => a.top - b.top).map((p) => p.id),
          cards.map((c) => c.id), context + ' 单列应按原顺序显示');
      }
    }
  }
  const mounted = await head.elementHandle();
  await all.click();
  await checkOpen(0);
  await all.click();
  assert(await mounted.evaluate((node) => node.isConnected), '批量切换不能重建列表');
  await loc('#specCatFilters [data-key=rule]').click();
  assert.equal(await tiles.count(), 6);
  await head.click();
  await loc('#specCatFilters [data-key=""]').click();
  await checkOpen(cards.length - 1);
  assert.equal(await head.getAttribute('aria-expanded'), 'false');
  assert.equal(await all.innerText(), '叠放收起');
  await all.click();
  await checkOpen(0);
  await page.evaluate(() => {
    const supports = CSS.supports.bind(CSS);
    CSS.supports = (...args) => args[0] === 'reading-flow' ? false : supports(...args);
  });
  await page.setViewportSize({ width: 920, height: 900 });
  await page.waitForFunction(() => document.querySelectorAll('#specTiles .spec-deck-col').length === 1);
  assert.deepEqual(await tiles.evaluateAll((items) => items.map((el) => el.dataset.card)), cards.map((c) => c.id));
  await head.focus();
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(() => document.activeElement.dataset.key), 'deck-1');
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForFunction(() => document.querySelectorAll('#specTiles .spec-deck-col').length === 2);
  await band.locator('[data-do=staleSpecs]').click();
  assert.equal(await tiles.count(), 5);
  assert.equal(await tiles.first().locator('[data-do=edit]').innerText(), '重验修订');
  await band.locator('[data-do=pendingSpecs]').click();
  assert.equal(await tiles.count(), 1);
  assert.equal(await tiles.locator('[data-do=edit]').innerText(), '核对');
  for (const c of cards) Object.assign(c, { state: 'draft', stale: false });
  cards.push({ ...cards[0], id: 'stale-25', code: 'K025', state: 'active', stale: true },
    { ...cards[1], id: 'retired-26', code: 'K026', state: 'retired', stale: true });
  await poll();
  const trigger = loc('#specBatchTrigger [data-do=batchAnalyzeCards]');
  await trigger.filter({ hasText: '（前 24 / 共 25 条）' }).waitFor();
  // Stop before dispatch, since these heads exist only in the synthetic viewport snapshot.
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  await page.route(/\/api\/core\??$/, async (route) => { await held; await route.abort('failed'); }, { times: 1 });
  try {
    const [req] = await Promise.all([page.waitForRequest((r) => r.method() === 'POST'), trigger.click()]);
    assert.equal(req.postDataJSON().action, 'batchAnalyzeKnowledge');
    assert.deepEqual(req.postDataJSON().cardIds, cards.slice(0, 24).map((c) => c.id));
    assert(await trigger.isDisabled());
    assert.equal(await trigger.innerText(), '正在批量分类与查重…');
  } finally {
    release();
  }
  await loc('#specBatchTrigger button:enabled').waitFor();
  await nav('flow');
  await loc('.flow-rail [data-do=flowCompose]').click();
  await loc('#flowMainCanvas #flowForm > .hint.attn:first-child').filter({ hasText: state.warning }).waitFor();
  assert.equal(await loc('#flowMainCanvas h2').filter({ hasText: '上下文如何分配' }).count(), 0);
  assert.equal(await loc('#flowForm + .stack').count(), 0);
  assert.equal((await loc('#flowForm').boundingBox()).width, (await loc('#flowMainCanvas').boundingBox()).width);
  console.log('PASS 主控台空态与入口、规格概览与双列独立叠放、单卡与批量展开、刷新保留、双色主题 320–1920px 无横向溢出');
}

async function searchGuards({ page, loc, nav, panel }) {
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.searchReplies = new Map();
    window.fetch = (url, options) => {
      const query = new URL(url, location.href).searchParams;
      if (query.get('read') !== 'search') return fetch(url, options);
      const q = query.get('q');
      return new Promise((resolve) => window.searchReplies.set(q, () => {
        window.searchReplies.delete(q);
        resolve(Response.json({ error: q }, { status: 503 }));
      }));
    };
  });
  for (const [view, lookup] of [['specs', '#specLookup'], ['memory', '#lookup']]) {
    await nav(view);
    const waitForSearch = async (query) => {
      await loc(lookup).fill(query);
      await page.waitForFunction((q) => window.searchReplies.has(q), query);
      return () => page.evaluate((q) => window.searchReplies.get(q)(), query);
    };
    const stale = await waitForSearch('过期检索失败');
    const active = await waitForSearch('当前检索失败');
    await loc('#goalChip').click();
    await active();
    await loc('#toast').filter({ hasText: '当前检索失败' }).waitFor();
    await stale();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.equal(await loc('#toast').textContent(), '当前检索失败');
    assert.equal(await panel.locator('#panelError').textContent(), '');
    await panel.locator('.actions [data-do=close]').click();
  }
  console.log('PASS 规格与知识检索忽略过期错误，当前错误不会覆盖无关弹窗');
}

async function quickReasons(ui) {
  const { page, loc, nav, panel, field, post, read } = ui;
  const group = panel.getByRole('group', { name: '常用理由快捷填入' });
  const chip = (phrase) => group.getByRole('button', { name: phrase, exact: true });
  const reason = field('reason');
  const metric = '项目核心指标要求，核对原件数值与单位无误';
  const limit = '项目硬边界要求，器件耐压与可靠性红线不可越过';
  const board = '板级/外围应用内容，芯片设计暂不考虑';
  const parasitic = '减少寄生电阻电感与高频耦合干扰';
  async function picked(phrase, expected) {
    assert.equal(await chip(phrase).getAttribute('aria-pressed'), String(expected));
    assert.equal(await chip(phrase).evaluate((el) => el.classList.contains('is-picked')), expected);
  }

  await nav('specs');
  await loc('[data-do=newSpecCard]').click();
  await field('kind').selectOption('target');
  await field('body').fill('合成规格：输入电压上限 5.5 V');
  const { data: spec } = await post('capture');
  const tile = loc('#specTiles [data-card="' + spec.id + '"]');
  await openSpec(tile);
  await tile.locator('[data-do=edit]').click();
  assert.match(await panel.locator('h2').innerText(), /修订或采纳/);
  assert.equal(await field('kind').inputValue(), 'target');
  assert.equal(await group.locator('button.reason-chip[type=button][data-reason-chip]').count(), 5);
  await picked(metric, false);
  await chip(metric).click();
  assert.equal(await panel.getAttribute('data-unsaved'), '1');
  assert.equal(await reason.inputValue(), metric);
  await field('kind').selectOption('rule');
  assert.equal(await chip(metric).count(), 0);
  await chip(limit).click();
  assert.equal(await reason.inputValue(), metric + '；' + limit);
  await picked(limit, true);
  await chip(limit).click();
  await picked(limit, false);
  assert.equal(await reason.inputValue(), metric);
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({ colorScheme });
    for (const width of [320, 375, 768, 1920]) {
      await page.setViewportSize({ width, height: 800 });
      assert(await group.evaluate((el) => [el.closest('dialog'), el, ...el.children].every(
        (node) => node.scrollWidth <= node.clientWidth)), colorScheme + ' ' + width + 'px 理由横向溢出');
    }
  }
  await field('kind').selectOption('question');
  await chip('已完成立项架构拍板，锁定选型边界').waitFor();
  await field('kind').selectOption('target');
  await picked(metric, true);
  assert(!await field('active').isChecked());
  await field('active').check();
  const revision = await post('revise');
  assert.deepEqual([revision.sent.state, revision.sent.reason], ['active', metric]);
  assert.equal(revision.sent.checkProjectConflict, true);
  await openSpec(tile.filter({ hasText: 'R2' }));
  await tile.locator('[data-do=retire]').click();
  assert.match(await panel.locator('h2').innerText(), /撤回 K001 · R2/);
  await panel.locator('.actions [data-do=close]').click();
  await tile.locator('[data-do=card]').click();
  await panel.locator('[data-do=retire]').click();
  assert.equal(await reason.inputValue(), '');
  await chip(board).click();
  assert.equal(await reason.inputValue(), board);
  assert.equal((await post('retire')).sent.reason, board);
  await panel.waitFor({ state: 'hidden' });
  const { history } = await read('history', spec.id);
  assert.deepEqual(history.slice(1).map((c) => [c.state, c.reason]), [['active', metric], ['retired', board]]);
  await tile.locator('.spec-index-head').filter({ hasText: '已撤回' }).waitFor();
  assert.equal(await tile.locator('[data-do=edit], [data-do=retire], [data-do=absorbCard]').count(), 0);
  console.log('PASS 规格理由随类型更新，多选、取消与两种主题换行正常，采纳和一键撤回理由按版回读');

  await nav('memory');
  const id = await seedCard(ui, false, 'K002');
  const knowledge = loc('#tiles [data-card="' + id + '"]');
  await openMem(knowledge);
  await knowledge.locator('[data-do=card]').click();
  await panel.locator('[data-do=edit]').click();
  await chip('模拟/PMIC通用设计做法，核实有效').waitFor();
  assert.match(await panel.locator('h2').innerText(), /修订或采纳/);
  assert.equal(await chip(metric).count(), 0);
  await reason.fill('手写核对； ' + parasitic + ' ');
  await picked(parasitic, true);
  const manual = '手写核对; ' + parasitic + ' ';
  await reason.fill(manual);
  await picked(parasitic, true);
  assert.equal(await reason.inputValue(), manual);
  await chip(parasitic).click();
  assert.equal(await reason.inputValue(), '手写核对');
  await reason.fill('核'.repeat(1000));
  assert(await chip(parasitic).isDisabled());
  await reason.fill('手写核对');
  await chip(parasitic).click();
  await field('body').fill(lesson.body + extra);
  assert.equal((await post('revise')).sent.reason, '手写核对；' + parasitic);
  await openMem(knowledge.filter({ hasText: 'R2' }));
  await knowledge.locator('[data-do=card]').click();
  await panel.locator('[data-do=retire]').click();
  assert.equal(await chip(board).count(), 0);
  await chip('仅适用旧工艺或旧拓扑，当前项目不复用').waitFor();
  await panel.locator('.actions [data-do=close]').click();

  await loc('#goalChip').click();
  const goal = '随阶段评审校准顶层性能指标范围';
  await chip(goal).click();
  assert.equal(await reason.inputValue(), goal);
  await field('goal').fill('合成目标：输入上限 5.5 V');
  assert.equal((await post('goal')).sent.reason, goal);
  await panel.waitFor({ state: 'hidden' });
  console.log('PASS 工程知识修订与撤回理由独立，手写、长度上限与项目目标快捷理由正常');
}

async function simplifyGoal({ page, loc, nav, panel, field, post, read }) {
  const legacy = '【项目定位与拓扑架构（源自 TI_TPS62088.pdf）】面向电池供电及嵌入式设备的微型高效率同步降压转换器。' +
    '主型号 TPS62088，另有 TPS62088A 和 TPS62089A 两款衍生型号，采用微型封装（p.1）。\n' +
    '输入 2.4–5.5 V，输出 1.2 V，4 MHz，负载 3 A，精度 ±1%。电感 0.47 µH，电容 22 µF。' +
    '静态电流 4 µA，结温 −40–125 °C，支持欠压锁定和过温保护。';
  const clean = [
    '- 同步降压，VIN 2.4–5.5 V，VOUT 1.2 V，4 MHz',
    '- 负载 3 A，精度 ±1%',
    '- 电感 0.47 µH，输出电容 22 µF',
    '- 静态电流 4 µA',
    '- 结温 −40–125 °C，UVLO、OTP',
  ].join('\n');
  const reason = '精简项目目标为纯芯片核心指标，剔除参考型号版本与营销描述';
  const requests = [];
  const ai = { ok: true, source: 'ai', engine: 'test-model', goal: clean, reason, warning: '' };
  let reply = ai;
  await page.route(/\/api\/core\??$/, async (route) => {
    const data = route.request().postDataJSON();
    if (data?.action !== 'simplifyGoal') return route.fallback();
    requests.push(data);
    await route.fulfill({ json: await reply });
  });
  await loc('#firstProject [name=name]').fill(projectName);
  await loc('#firstProject [name=goal]').fill(legacy);
  const { data: { id: projectId } } = await post('project', loc('#firstProject button'));
  await loc('#captureText').waitFor();
  await nav('specs');
  const current = loc('#specsTopBand .panel').filter({ hasText: '当前目标' });
  const revise = current.locator('[data-do=goal]'), goal = field('goal'), run = panel.locator('#simplifyGoalBtn');
  const status = panel.locator('#simplifyGoalStatus'), count = panel.locator('[name=goal] + .aw-count');
  assert.equal(await current.locator('.cardBody').innerText(), legacy);
  assert.equal(await revise.innerText(), 'R1 · 修订');
  await current.getByRole('button', { name: '✨ 精简', exact: true }).click();
  await panel.locator('h2').filter({ hasText: '修订项目目标 · R1' }).waitFor();
  await status.filter({ hasText: '已提炼为纯芯片核心指标（test-model）' }).waitFor();
  assert.deepEqual(requests, [{ action: 'simplifyGoal', projectId, goal: legacy }]);
  assert.equal(await goal.inputValue(), clean);
  assert.equal(await field('reason').inputValue(), reason);
  assert.equal(await count.innerText(), '当前 ' + clean.length + ' / 上限 12000');
  assert.equal(await panel.getAttribute('data-unsaved'), '1');
  assert.equal(await run.innerText(), '✨ 一键精简为纯核心指标（去型号与包装）');
  assert.equal(await status.getAttribute('class'), 'mint');
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({ colorScheme });
    await loc('html[data-theme=' + colorScheme + ']').waitFor();
    for (const width of [320, 375, 768, 920, 971, 1440, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await loc('#panel, .goal-head-actions, .goal-head-actions > *, .goal-simplify-bar, .goal-simplify-bar > *')
        .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.id || el.className));
      assert.deepEqual(overflow, [], colorScheme + ' ' + width + 'px 精简操作区横向溢出 ' + overflow.join(', '));
    }
  }
  const before = (await read('state', '', projectId)).project;
  assert.deepEqual([before.rev, before.goal], [1, legacy]);
  const { sent } = await post('goal', panel.getByRole('button', { name: '保存新目标' }));
  assert.deepEqual([sent.projectId, sent.rev, sent.goal, sent.reason], [projectId, 1, clean, reason]);
  await revise.filter({ hasText: 'R2 · 修订' }).waitFor();
  assert.equal(await current.locator('.cardBody').innerText(), clean);
  const after = (await read('state', '', projectId)).project;
  assert.deepEqual([after.rev, after.goal], [2, clean]);

  // Normal revision starts idle. Hold the advisory response until the engineer has typed.
  await revise.click();
  assert.equal(await status.textContent(), '');
  await goal.fill('');
  await run.click();
  await loc('#toast').filter({ hasText: '请先填写或导入项目目标。' }).waitFor();
  assert(await goal.evaluate((el) => el === document.activeElement));
  assert.equal(requests.length, 1);
  await goal.fill(legacy);
  let release;
  reply = new Promise((resolve) => { release = resolve; });
  await run.click();
  await status.filter({ hasText: '正在剔除参考型号版本与营销描述' }).waitFor();
  assert(await run.isDisabled());
  const manual = clean + '\n- 手动补充负载阶跃条件';
  await goal.fill(manual);
  await field('reason').fill('补充手工核实条件');
  release(ai);
  await status.filter({ hasText: '已保留你的输入' }).waitFor();
  assert.equal(await goal.inputValue(), manual);
  assert.equal(await count.innerText(), '当前 ' + manual.length + ' / 上限 12000');
  assert.equal(await status.getAttribute('class'), 'amber');
  assert(await run.isEnabled());
  reply = { ...ai, goal: '  ' };
  await run.click();
  await status.filter({ hasText: '未能生成精简目标，请重试或手动删减。' }).waitFor();
  assert.equal(await goal.inputValue(), manual);
  assert(await run.isEnabled());
  reply = { ...ai, source: 'template', engine: '', warning: '已按本机规则精简，请复核。' };
  await run.click();
  await status.filter({ hasText: reply.warning }).waitFor();
  assert.deepEqual(requests.map((r) => r.goal), [legacy, legacy, manual, manual]);
  assert.equal(await goal.inputValue(), clean);
  assert.equal(await field('reason').inputValue(), '补充手工核实条件');
  assert.equal(await status.getAttribute('class'), 'amber');
  console.log('PASS 目标精简仅回填草稿，保存后 R2 回读一致；保留并发手改和已有理由，支持本机回退与明暗窄屏');
}

async function checkMemoryDeck(ui, library) {
  const { loc } = ui;
  await loc('#libraryFilters [data-key=' + library + ']').click();
  const deck = loc('section#memDeckPanel.specs-deck-panel');
  assert.equal(await loc('#content > .grid, #kindSel, #content [data-do=pendingCards]').count(), 0);
  assert.equal(await loc('#content h2').filter({ hasText: '可复用的经验' }).count(), 0);
  assert.equal((await deck.boundingBox()).width, (await loc('#content > .page-heading').boundingBox()).width);
  const columns = deck.locator('#tiles .spec-deck-cols > .spec-deck-col');
  const cards = columns.locator('.spec-index-card'), count = await cards.count();
  assert(count >= 2);
  assert.equal(await columns.count(), 2);
  assert.equal(await cards.evaluateAll((nodes) => new Set(nodes.map((el) => el.getBoundingClientRect().left)).size), 2);
  assert.equal(await cards.locator('[data-do=toggleMemCard] .spec-index-title').count(), count);
  assert.equal(await deck.locator('#memCatFilters [aria-pressed=true]').innerText(), '全部 ' + count);
  const all = deck.locator('#memToggleAll[data-do=toggleAllMem][aria-controls=tiles]');
  assert.equal(await all.innerText(), '展开全部');
  await all.click();
  assert.equal(await all.innerText(), '叠放收起');
  assert.equal(await cards.locator('.spec-index-body:visible [data-do=card]').count(), count);
  assert.equal(await cards.locator('[data-do=toggleMemCard][aria-expanded=true]').count(), count);
  await lifecycleWidths(ui, '知识库 ' + library);
  await all.click();
  assert.equal(await cards.locator('.spec-index-body[hidden]').count(), count);
  const head = cards.first().locator('[data-do=toggleMemCard]');
  await head.press('Enter');
  assert.equal(await cards.locator('.spec-index-body:visible').count(), 1);
  await head.press('Space');
  assert.equal(await cards.locator('[data-do=toggleMemCard][aria-expanded=false]').count(), count);
  console.log('PASS 全宽双列知识库 ' + library + ' 逐卡与全部展开、键盘收起及双色主题 320–1920px 布局');
}

async function specsAndKnowledgeSeparation(ui) {
  const { loc, nav, field, post, panel } = ui;
  const specs = loc('#nav [data-key=specs]'), memory = loc('#nav [data-key=memory]');
  const spec = (id) => loc('#specTiles [data-card="' + id + '"]');
  const knowledge = (id) => loc('#tiles [data-card="' + id + '"]');
  async function counts(specCount, kbCount) {
    assert.equal(await specs.locator('.sideCount').textContent(), String(specCount));
    assert.equal(await memory.locator('.sideCount').textContent(), String(kbCount));
  }
  async function specEditor() {
    assert.deepEqual(await optionValues(field('kind')), ['rule', 'target', 'question']);
    assert.equal(await panel.locator('input[type=radio][name=library]').count(), 0);
  }
  async function createSpec(kind, title, body, active = false, tags = []) {
    await loc('[data-do=newSpecCard]').click();
    await specEditor();
    await field('kind').selectOption(kind);
    await field('title').fill(title);
    await field('body').fill(body);
    if (tags.length) {
      await field('tags').fill([...tags, '超额标签'].join('，'));
      await loc('#confirmAction').click();
      await loc('#panelError').filter({ hasText: '最多填写 23 个自定义标签' }).waitFor();
      await field('tags').fill(['规格基线', ...tags, ' ' + tags[0] + ' '].join('，'));
    }
    if (active) await field('active').check();
    const { sent, data } = await post('capture');
    assert.equal(sent.library, 'project');
    assert.deepEqual([sent.kind, sent.state], [kind, active ? 'active' : 'draft']);
    assert.deepEqual(sent.tags, ['规格基线', ...tags]);
    await spec(data.id).filter({ hasText: title }).waitFor();
    return data.id;
  }
  async function checkAbsorb(card, label, count, specTag) {
    if (specTag) {
      await card.locator('.spec-index-head').getByText(specTag, { exact: true }).waitFor();
      await openSpec(card);
    } else await openMem(card.filter({ hasText: label }));
    assert.equal(await card.locator('[data-do=absorbCard]').count(), count, label + ' 列表');
    await card.locator('[data-do=card]').first().click();
    await panel.filter({ hasText: label }).waitFor();
    assert.equal(await panel.locator('[data-do=absorbCard]').count(), count, label + ' 详情');
    await panel.locator('.actions [data-do=close]').click();
  }

  assert.match(await specs.innerText(), /目标与规格/);
  assert.match(await memory.innerText(), /知识库/);
  await counts(0, 0);
  await nav('specs');
  await loc('[data-do=importDocCards]').waitFor();
  const target = await createSpec('target', '输入电压范围', 'VIN = 2.25 V ~ 5.5 V');
  await counts(1, 0);
  const customTags = Array.from({ length: 23 }, (_, i) => '自定义' + (i + 1));
  const rule = await createSpec('rule', 'SW 瞬态耐压', '合成边界：SW 峰值不得超过 6 V。', true, customTags);
  assert.deepEqual((await ui.read('history', rule)).history.at(-1).tags, ['规格基线', ...customTags]);
  await counts(2, 0);
  assert.deepEqual(await loc('#specCatFilters [data-do=specKindFilter]').allTextContents(), [
    '全部基线 2', '硬边界规则 1', '定量电气规格 1', '立项待拍板 0',
  ]);
  assert.equal(await loc('#specKindSel').count(), 0);
  assert.equal(await loc('#specCatFilters [data-key=note]').count(), 0);
  await checkAbsorb(spec(target), '项目规格指标', 0, '指标');
  await loc('#content [data-do=pendingSpecs]').filter({ hasText: '规格待核 1 条' }).waitFor();

  // Hold the real R1 search reply. Verifying in the drawer updates state without replacing #specTiles.
  await ui.page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const res = await fetch(...args);
      if (new URL(res.url).searchParams.get('read') !== 'search') return res;
      window.fetch = fetch;
      const data = await res.json();
      res.json = () => new Promise((resolve) => { window.releaseSpecSearch = () => resolve(data); });
      return res;
    };
  });
  await loc('#specLookup').fill('输入电压');
  await ui.page.waitForFunction(() => !!window.releaseSpecSearch);
  await spec(target).filter({ hasText: 'R1' }).waitFor();
  await openSpec(spec(target));
  await spec(target).locator('[data-do=source]').click();
  const detail = loc('#knowledgeDrawer .ck-inspector');
  await detail.locator('[data-ck=card][data-id="' + target + '"]').waitFor();
  assert.equal(await detail.locator('[data-ck=absorb], [data-do=absorbCard]').count(), 0);
  assert.equal(await loc('#knowledgeDrawer [data-do=absorbCard][data-key="' + target + '"]').count(), 0);
  await detail.locator('[data-ck=verify]').click();
  await specEditor();
  assert.equal(await field('kind').inputValue(), 'target');
  await field('tags').fill('输入范围');
  await field('reason').fill('核实合成指标');
  await field('active').check();
  const { sent } = await post('revise');
  assert.equal(sent.library, 'project');
  assert.deepEqual(sent.tags, ['规格基线', '输入范围']);
  await panel.waitFor({ state: 'hidden' });
  // Closing the lineage drawer reissues the same query against R2.
  await loc('#knowledgeDrawer .ck-close').click();
  await loc('#specCatFilters [data-key=""]').click();
  await spec(target).filter({ hasText: 'R2' }).waitFor();
  await ui.page.evaluate(() => {
    window.releaseSpecSearch();
    delete window.releaseSpecSearch;
    return new Promise(requestAnimationFrame);
  });
  assert.match(await spec(target).textContent(), /R2/);
  assert.equal(await spec(rule).count(), 0);
  await spec(target).filter({ hasText: 'R2' }).waitFor();
  await loc('#specLookup').fill('');
  await spec(rule).waitFor();
  console.log('PASS 规格基线含标记最多 24 个标签，同一检索的 R1 迟到响应未回滚 R2');

  await loc('#specCatFilters [data-do=specKindFilter][data-key=rule]').click();
  assert.equal(await spec(target).count(), 0);
  await spec(rule).waitFor();
  await loc('#specCatFilters [data-do=specKindFilter][data-key=target]').click();
  await spec(target).waitFor();
  assert.equal(await spec(rule).count(), 0);
  await loc('#specFilters [data-do=specFilter][data-key=active]').click();
  await loc('#specLookup').fill('输入电压');
  await nav('memory');
  assert.equal(await loc('#tiles [data-card], [data-do=importDocCards]').count(), 0);
  assert.equal(await loc('#kindSel').count(), 0);
  const kinds = loc('#memCatFilters [data-do=memKindFilter]');
  assert.deepEqual(await kinds.evaluateAll((nodes) => nodes.map((el) => el.dataset.key)), ['', ...knowledgeKinds]);
  assert(await loc('#memToggleAll').isDisabled());
  assert.equal(await loc('#lookup').inputValue(), '');
  assert.equal(await loc('#filters .sel').getAttribute('data-key'), 'all');
  const experience = await seedCard(ui, false, 'K003');
  await counts(2, 1);
  assert.equal(await loc('#tiles [data-card]').count(), 1);
  assert.equal(await knowledge(experience).locator('[data-do=toggleMemCard]').getAttribute('aria-expanded'), 'false');
  await checkAbsorb(knowledge(experience), '设计经验', 1);
  assert.deepEqual(await loc('#libraryFilters [data-do=libFilter]').allTextContents(), [
    '本项目模块经验 1', '本人跨项目知识 0', '历史结项存档 0',
  ]);
  await loc('#libraryFilters [data-key=personal]').click();
  assert.equal(await knowledge(experience).count(), 0);
  await loc('#libraryFilters [data-key=project]').click();
  await knowledge(experience).waitFor();
  await loc('#memCatFilters [data-key=lesson]').click();
  await loc('#lookup').fill('负载阶跃');
  await nav('specs');
  await spec(target).waitFor();
  assert.equal(await loc('#specLookup').inputValue(), '输入电压');
  assert.equal(await loc('#specCatFilters [aria-pressed=true]').getAttribute('data-key'), 'target');
  assert.equal(await loc('#specFilters .sel').getAttribute('data-key'), 'active');
  assert.equal(await spec(experience).count(), 0);
  await nav('memory');
  await knowledge(experience).waitFor();
  assert.equal(await loc('#lookup').inputValue(), '负载阶跃');
  assert.equal(await loc('#memCatFilters [aria-pressed=true]').getAttribute('data-key'), 'lesson');

  // Same rule kind, different purpose. A reusable rule belongs with lessons.
  await loc('#lookup').fill('');
  await loc('#memCatFilters [data-key=""]').click();
  await loc('[data-do=newCard]').click();
  await field('kind').selectOption('rule');
  await field('body').fill('反馈采样线应远离开关节点。');
  const guideline = await post('capture');
  assert(!guideline.sent.tags.includes('规格基线'));
  await knowledge(guideline.data.id).waitFor();
  await counts(2, 2);
  assert.deepEqual(await kinds.allTextContents(), [
    '全部 2', '设计经验 1', '失效反例 0', '电路 / 版图设计准则 1', '架构与设计决定 0', '仿真与实测证据 0', '设计随手记 0',
  ]);
  await loc('#filters [data-key=draft]').click();
  assert.deepEqual((await kinds.allTextContents()).slice(0, 4), ['全部 1', '设计经验 0', '失效反例 0', '电路 / 版图设计准则 1']);
  await loc('#filters [data-key=all]').click();
  await loc('#lookup').fill('负载阶跃');
  await loc('#memCatFilters [data-key=rule]').filter({ hasText: '电路 / 版图设计准则 0' }).waitFor();
  assert.equal(await knowledge(guideline.data.id).count(), 0);
  await loc('#lookup').fill('');
  await knowledge(guideline.data.id).waitFor();
  await nav('specs');
  await loc('#specLookup').fill('');
  await loc('#specCatFilters [data-do=specKindFilter][data-key=""]').click();
  await loc('#specFilters [data-key=all]').click();
  const question = await createSpec('question', '待确认的关断电流', '是否需要分温度段验收？');
  await counts(3, 2);
  await checkAbsorb(spec(question), '立项待拍板', 0, '待拍板');
  assert.equal(await spec(guideline.data.id).count(), 0);
  await loc('#content [data-do=archiveProject]').click();
  await panel.locator('.archive-review').waitFor();
  const copies = await field('promotePersonal').evaluateAll((inputs) => inputs.map((input) => input.value));
  assert(!copies.includes(target) && !copies.includes(question));
  assert(copies.includes(rule) && copies.includes(experience));
  await panel.locator('.actions [data-do=close]').click();
  for (const [action, title, list, id] of [
    ['pendingSpecs', '规格待核 1 条', '#specTiles', question],
    ['pendingCards', '模块经验待核 1 条', '#tiles', guideline.data.id],
  ]) {
    await nav('home');
    assert.equal(await loc('#recentNotes [data-do=card][data-key="' + question + '"]').count(), 0);
    await loc('.inbox-card [data-do=' + action + ']').filter({ hasText: title }).click();
    await loc(list + ' [data-card="' + id + '"]').waitFor();
    assert.equal(await loc(list + ' [data-card]').count(), 1);
  }

  await nav('flow');
  assert.equal(await loc('#flowNotes [value="' + question + '"]').count(), 0);
  const basis = (heading) => loc('#flowForm details').filter({ has: loc('summary').filter({ hasText: heading }) });
  const baseline = basis('本项目现行规格与硬边界标尺 · 2 条');
  const knowhow = basis('本项目模块设计经验 · 1 条');
  await baseline.locator('summary').click();
  await knowhow.locator('summary').click();
  await baseline.locator('select[data-policy="' + target + '"]').selectOption('include');
  await knowhow.locator('select[data-policy="' + experience + '"]').selectOption('include');
  assert.match(await baseline.innerText(), /SW 瞬态耐压.*常驻/s);
  assert.equal(await baseline.locator('select[data-policy]').count(), 1);
  assert.equal(await knowhow.locator('select[data-policy]').count(), 1);
  await nav('specs');
  await nav('flow');
  for (const group of [baseline, knowhow]) {
    assert(await group.evaluate((node) => node.open));
    assert.equal(await group.locator('select[data-policy]').inputValue(), 'include');
  }
  console.log('PASS 规格与知识分页面计数、建卡、独立筛选、吸收入口与两组现行派工依据');

  // The document parser is simulated. The file inputs, batch writes and refreshed lists are real.
  let uploadPreview;
  const ingest = async (route) => {
    const req = route.request();
    if (req.method() !== 'POST' || req.postDataJSON().action !== 'ingestDocument') return route.fallback();
    const { mode, fileName } = req.postDataJSON();
    if (mode === 'cards_only') {
      const live = panel.locator('.doc-ingest-live');
      await live.filter({ hasText: /第 2\/2 步.*已用时 \d+s/ }).waitFor();
      uploadPreview = await live.textContent();
    }
    const candidate = mode === 'task_spec'
      ? { kind: 'rule', title: '开关节点限值', tags: ['文档导入', '规格基线'] }
      : { kind: 'note', title: '测试条件备注', tags: ['文档导入'] };
    return route.fulfill({ json: { ok: true, fileName, source: 'ai', engine: 'fixture-architect · low', candidateCards: [
      { ...candidate, body: candidate.title + '，合成样例', source: fileName + ' · [p.1]', scope: 'TT' },
    ] } });
  };
  const commandRoute = /\/api\/core\??$/;
  await ui.page.route(commandRoute, ingest);
  const doc = { name: 'synthetic.txt', mimeType: 'text/plain', buffer: Buffer.from('合成规格') };
  await loc('#planDocInput').setInputFiles(doc);
  const plan = loc('#planSummary [data-do=importPlanDocCards]');
  assert.equal(await plan.textContent(), '将提炼的 1 条规格与边界存入「目标与规格」');
  const batch = await post('batchCaptureDrafts', plan);
  assert.equal(batch.sent.origin, 'worker');
  assert.deepEqual(batch.sent.cards[0].tags, ['规格基线', '文档导入']);
  await loc('#planSummary').filter({ hasText: '已存入本项目规格与边界' }).waitFor();
  await specs.locator('.sideCount').filter({ hasText: /^4$/ }).waitFor();
  await nav('specs');
  const routed = { ...await ui.read('state', ''), enabled: true, model: 'default-model', ingestReady: false, ingestModel: '' };
  const stateRoute = '**/api/core?read=state*';
  await ui.page.route(stateRoute, (route) => route.fulfill({ json: routed }));
  await loc('[data-do=refresh]').click();
  await loc('[data-do=refresh]:not([data-busy])').waitFor();
  await loc('[data-do=importDocCards]').click();
  await panel.locator('[data-doc-upload=cards]').setInputFiles(doc);
  await field('ingestCard').waitFor();
  assert.match(uploadPreview, /正在按本机规则提取文档规格与边界草稿/);
  ui.page.once('dialog', (dialog) => dialog.accept());
  await panel.locator('.actions [data-do=close]').click();
  Object.assign(routed, { ingestReady: true, ingestModel: 'custom-architect · low' });
  await loc('[data-do=refresh]').click();
  await loc('[data-do=refresh]:not([data-busy])').waitFor();
  await loc('[data-do=importDocCards]').click();
  await panel.locator('[data-doc-upload=cards]').setInputFiles(doc);
  await field('ingestCard').waitFor();
  assert.match(uploadPreview, /custom-architect · low/);
  assert(!uploadPreview.includes('default-model'));
  await ui.page.unroute(stateRoute);
  await panel.locator('.doc-ingest-preview .cardline').filter({ hasText: 'fixture-architect · low' }).waitFor();
  const imported = await post('batchCaptureDrafts');
  assert.equal(imported.sent.origin, 'worker');
  assert.equal(imported.sent.cards[0].state, 'draft');
  assert.deepEqual(imported.sent.cards[0].tags, ['规格基线', '文档导入']);
  const note = loc('#specTiles [data-card]').filter({ hasText: '测试条件备注' });
  await note.waitFor();
  await ui.page.unroute(commandRoute, ingest);
  await counts(5, 2);
  await loc('#specCatFilters [data-do=specKindFilter][data-key=note]').click();
  assert.equal(await loc('#specCatFilters [aria-pressed=true]').textContent(), '规格备注 1');
  await openSpec(note);
  await note.locator('[data-do=edit]').click();
  assert.deepEqual(await optionValues(field('kind')), ['rule', 'target', 'question', 'note']);
  assert.equal(await field('kind').inputValue(), 'note');
  await panel.locator('.actions [data-do=close]').click();
  console.log('PASS 派工与规格页导入保留基线标签、待核状态和旧规格备注类型');

  // Exercise edited conversions so the editor's tags go through capture, independent of one-click copy.
  await loc('#specCatFilters [data-do=specKindFilter][data-key=rule]').click();
  const importedRule = loc('#specTiles [data-card]').filter({ hasText: '开关节点限值' });
  await openSpec(importedRule);
  await importedRule.locator('[data-do=absorbCard]').click();
  await assertDraftConversion(ui);
  assert.equal(await field('tags').inputValue(), '');
  await field('tags').fill('通用耐压');
  const personal = await post('capture');
  assert.deepEqual([personal.sent.library, personal.sent.kind, personal.sent.tags], ['personal', 'rule', ['通用耐压']]);
  assert.match(personal.data.code, /^M\d+$/);
  await memory.locator('.sideCount').filter({ hasText: /^3$/ }).waitFor();
  await nav('memory');
  await loc('#libraryFilters [data-key=personal]').click();
  const history = await ui.read('history', personal.data.id);
  const m = history.history.at(-1);
  assert.deepEqual(m.tags, ['通用耐压']);
  // A legacy personal copy may still carry both markers. Promotion must strip them independently.
  await ui.page.route('**/api/core?read=history*', (route) => route.fulfill({ json: {
    ...history, history: [{ ...m, tags: ['文档导入', ...m.tags, '规格基线'] }],
  } }), { times: 1 });
  await openMem(knowledge(m.id));
  await knowledge(m.id).locator('[data-do=promoteCard]').click();
  await assertDraftConversion(ui);
  assert.equal(await field('tags').inputValue(), '通用耐压');
  await field('title').fill('转入项目的通用耐压准则');
  const promoted = await post('capture');
  const projectRule = (await ui.read('history', promoted.data.id)).history.at(-1);
  assert.deepEqual([projectRule.library, projectRule.kind, projectRule.tags], ['project', 'rule', ['通用耐压']]);
  await knowledge(promoted.data.id).filter({ hasText: '转入项目的通用耐压准则' }).waitFor();
  await nav('specs');
  await loc('#specFilters [data-key=all]').click();
  assert.equal(await spec(promoted.data.id).count(), 0);
  await counts(5, 4);
  // One-click conversion must also drop reserved tags atomically via convertKnowledgeCard.
  await openSpec(spec(rule));
  await spec(rule).locator('[data-do=absorbCard]').click();
  await field('title').fill('不应保存的临时改动');
  ui.page.once('dialog', (d) => d.accept());
  const direct = await post('convertKnowledgeCard', loc('#convertKnowledgeCard'));
  const saved = (await ui.read('history', direct.data.id)).history.at(-1);
  assert.deepEqual([saved.library, saved.title, saved.tags], ['personal', 'SW 瞬态耐压', customTags]);
  assert.deepEqual([saved.state, !!saved.shared, saved.refs], ['draft', false, []]);
  assert(saved.source.includes('K002@r1'));
  // Legacy M cards from before the PMIC kind restrictions must use the editor's fallback kind.
  await loc('#toast').filter({ hasText: saved.code }).waitFor();
  await nav('memory');
  await checkMemoryDeck(ui, 'project');
  await checkMemoryDeck(ui, 'personal');
  await ui.page.route('**/api/core?read=history*', (route) => route.fulfill({ json: {
    ...history, history: [{ ...m, kind: 'target' }],
  } }), { times: 2 });
  await openMem(knowledge(m.id));
  await knowledge(m.id).locator('[data-do=promoteCard]').click();
  assert.equal(await field('kind').inputValue(), 'note');
  const legacy = await post('capture');
  assert.equal(legacy.sent.kind, 'note');
  await knowledge(legacy.data.id).waitFor();
  console.log('PASS 规格规则吸收为 M 卡、旧标记清理与转回项目后仅出现在工程知识库');
}

async function companionFeedbackDock({ page, loc, nav, panel, field, post, read }) {
  // Replay a completed report and its updates without dispatching a model request.
  const snapshot = await read('state', ''), phrase = 'VIN = 5.5 V，IOUT = 2 A';
  const result = { kind: 'result', version: 1, text: '额定工况：' + phrase + '。请复核瞬态峰值。' };
  const step = { id: 'W-002', rev: 3, worker: 'design', state: 'done', phase: 'work', history: [result],
    goal: '核对输入与负载', context: '', coreRefs: [] };
  const run = { id: 'R-001', task: '核对设计边界', flow: 'design', goalRev: 1, accept: '逐项核实单位和工况',
    updated: Date.now(), done: 2, state: 'done', reasons: [], stale: false,
    steps: [{ ...step, id: 'W-001', worker: 'architect', history: [{ ...result, text: '输入与负载边界待复核。' }] }, step] };
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: { ...snapshot, runs: [run] } }));
  await page.route('**/api/core?read=run*', (route) => route.fulfill({ json: run }));
  await nav('flow');
  await loc('[data-do=refresh]').click();
  await loc('.flow-rail [data-do=selectFlowRun][data-key="R-001"]').click();
  const dialog = loc('#panel[open]');
  let main = loc('#flowReader'), sub = loc('#panel.is-docked[open]');
  const task = main.locator('[data-step="W-002"]'), report = task.locator('pre').filter({ hasText: phrase });
  const ask = task.getByRole('button', { name: '追问' }), note = sub.locator('[name=note]');
  const dock = (side) => panel.locator('[data-do=setSubDock][data-key=' + side + ']').click();
  const close = () => panel.locator('.actions [data-do=close]').click();
  const mounted = await main.elementHandle();
  async function quote(source, selected = phrase) {
    // Use real mouse selection: a programmatically added Range can hide an inert page.
    const rect = await source.evaluate((el, phrase) => {
      el.scrollIntoView({ block: 'center', behavior: 'instant' });
      const start = el.textContent.indexOf(phrase), range = document.createRange();
      range.setStart(el.firstChild, start);
      range.setEnd(el.firstChild, start + phrase.length);
      const { left, right, y, height } = range.getBoundingClientRect();
      return { left, right, mid: y + height / 2 };
    }, selected);
    await page.mouse.move(rect.left + 1, rect.mid);
    await page.mouse.down();
    await page.mouse.move(rect.right - 1, rect.mid, { steps: 6 });
    await page.mouse.up();
    assert.equal(await page.evaluate(() => String(getSelection())), selected);
    await panel.getByRole('button', { name: '＋ 引用选中原文' }).click();
  }
  async function layout(side, original, editor) {
    assert(await original.isVisible() && await editor.isVisible());
    for (const node of [original, editor]) await node.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
    const [a, b, c, d] = await Promise.all([main, sub, original, editor].map((el) => el.boundingBox()));
    const separate = (x, y) => side === 'left' ? y.x + y.width <= x.x :
      side === 'right' ? x.x + x.width <= y.x : x.y + x.height <= y.y;
    assert((side === 'bottom' || separate(a, b)) && separate(c, d), side + ' 停靠位置错误或原文与输入框重叠 ' +
      JSON.stringify([a, b, c, d]));
    for (const target of [original, editor]) {
      assert(await target.evaluate((el) => {
        const box = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
      }), side + ' 原文或输入框被遮挡');
    }
  }
  async function widths(side) {
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme });
      await loc('html[data-theme=' + colorScheme + ']').waitFor();
      for (const width of [320, 375, 768, 880, 881, 1280, 1920]) {
        await page.setViewportSize({ width, height: 900 });
        await page.evaluate(() => new Promise(requestAnimationFrame));
        const overflow = await loc('html, #flowMainCanvas, #flowReader, #panel, #panelBody, #panelForm, .dialog-workspace, .dialog-main, ' +
          '#subPanel:not([hidden]), #panel :is(.caption,.caption-tools,.inside,.actions,.sub-caption,.sub-inside,.sub-actions,.quote-tools)')
          .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.id || el.className || el.tagName));
        assert.deepEqual(overflow, [], side + ' ' + colorScheme + ' ' + width + 'px 反馈面板横向溢出');
        if (width === 880 && await sub.isVisible()) await layout('bottom', report, note);
      }
    }
    await page.setViewportSize({ width: 1540, height: 975 });
    await page.evaluate(() => new Promise(requestAnimationFrame));
  }

  await main.locator('[data-step="W-001"] > summary').click();
  assert.equal(await dialog.count(), 0);
  await ask.click();
  await note.waitFor();
  assert(await panel.evaluate((form) => form.classList.contains('run-companion')));
  assert.equal(await dialog.getAttribute('data-subdock'), 'right');
  assert.equal(await sub.locator('.actions #panelError, .actions #confirmAction').count(), 2);
  assert.equal(await panel.locator('#confirmAction').count(), 1);
  await sub.locator('[data-do=quoteSelection]').click();
  assert.match(await loc('#toast').innerText(), /请先在报告或页面中划选/);
  assert.equal(await panel.getAttribute('data-unsaved'), null);
  await sub.locator('#confirmAction').click();
  assert(await note.evaluate((el) => el.validity.valueMissing && el === document.activeElement));
  await layout('right', report, note);
  for (const side of ['left', 'bottom', 'right']) {
    await dock(side);
    assert.equal(await dialog.getAttribute('data-subdock'), side);
    assert.equal(await sub.locator('[data-do=setSubDock][aria-pressed=true]').getAttribute('data-key'), side);
    assert.equal(await page.evaluate(() => localStorage.getItem('aw.subdock')), side);
    await layout(side, report, note);
    await widths(side);
  }
  await quote(report);
  const expected = '针对「' + phrase + '」：';
  assert.equal(await note.inputValue(), expected);
  assert.equal(await panel.getAttribute('data-unsaved'), '1');
  assert.match(await sub.locator('.aw-count').innerText(), new RegExp('当前 ' + expected.length + ' / 上限 3000'));
  await note.fill('核实参数后再提交。');
  await note.evaluate((el) => el.setSelectionRange(2, 4));
  await quote(report);
  const revised = '核实\n' + expected + '后再提交。';
  assert.equal(await note.inputValue(), revised);
  const draft = await note.elementHandle(), offset = await main.evaluate((el) => el.scrollTop);
  result.text += '（已复核）';
  snapshot.version++;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await report.filter({ hasText: '已复核' }).waitFor();
  assert(await task.evaluate((el) => el.open && el.classList.contains('is-acting')));
  assert(await main.locator('[data-step="W-001"]').evaluate((el) => el.open));
  assert(await draft.evaluate((el) => el.isConnected));
  assert.equal(await note.inputValue(), revised);
  assert.equal(await main.evaluate((el) => el.scrollTop), offset);
  page.once('dialog', (d) => d.dismiss());
  await page.keyboard.press('Escape');
  assert.equal(await note.inputValue(), revised);
  page.once('dialog', (d) => d.accept());
  await close();
  assert(await sub.isHidden() && await main.isVisible());
  assert(await mounted.evaluate((el) => el.isConnected));

  await task.locator('[data-do=distillJobCards]').click();
  const excerpt = sub.locator('[name=text]');
  assert.equal(await excerpt.getAttribute('maxlength'), '16000');
  await quote(report);
  assert.equal(await excerpt.inputValue(), phrase);
  await excerpt.fill('额定工况：待填。');
  await excerpt.evaluate((el) => el.setSelectionRange(5, 7));
  await quote(report);
  assert.equal(await excerpt.inputValue(), '额定工况：' + phrase + '。');
  await excerpt.fill('V'.repeat(15995));
  await quote(report);
  assert.equal(await excerpt.inputValue(), 'V'.repeat(15995));
  assert.match(await loc('#panelError').innerText(), /选文超过剩余字数/);
  page.once('dialog', (d) => d.accept());
  await page.keyboard.press('Escape');
  await sub.waitFor({ state: 'hidden' });
  // A docked V1 sheet outlives a reader poll. An old excerpt needs review,
  // while a fresh V2 selection must carry V2 even though the job rev is 3.
  await task.locator('[data-do=distillJobCards]').click();
  await excerpt.fill(result.text);
  result.version = 2;
  result.text += '（第二版）';
  snapshot.version++;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await report.filter({ hasText: '第二版' }).waitFor();
  await excerpt.press('End');
  await excerpt.press('x');
  assert.match(await sub.locator('.hint').innerText(), /W-002 V1/);
  await sub.locator('#confirmAction').click();
  await loc('#panelError').filter({ hasText: '交付版本已变化' }).waitFor();
  const otherStep = main.locator('[data-step="W-001"]');
  const summary = otherStep.locator(':scope > summary');
  await summary.focus();
  assert(await summary.evaluate((el) => el === document.activeElement));
  if (!await otherStep.evaluate((el) => el.open)) await summary.press('Enter');
  await quote(otherStep.locator(':scope > pre.word'), '输入与负载边界待复核。');
  assert.match(await sub.locator('.hint').innerText(), /W-002 V1/);
  await excerpt.evaluate((el) => el.setSelectionRange(0, el.value.length));
  await quote(report);
  assert.equal(await excerpt.inputValue(), phrase);
  assert.match(await sub.locator('.hint').innerText(), /W-002 V2/);
  await excerpt.fill(result.text);
  await page.route(/\/api\/core\??$/, (route) => route.fulfill({ json: { ok: true, count: 1 } }), { times: 1 });
  const { sent: distilled } = await post('distillArchitectureCards');
  assert.deepEqual([distilled.jobId, distilled.sourceLabel, distilled.text], [step.id, 'AI 作业 · W-002 V2', result.text]);
  assert(!Object.hasOwn(distilled, 'stepVersion'));
  await sub.waitFor({ state: 'hidden' });
  await task.getByRole('button', { name: '退回修改' }).click();
  await note.fill('请复核负载阶跃。');
  await sub.locator('#confirmAction').click();
  assert.match(await sub.locator('#panelError').innerText(), /请先确认/);
  await sub.locator('[name=confirm]').check();
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  await page.route(/\/api\/core\??$/, async (route) => {
    await pending;
    result.text += '（已退回）';
    return route.fulfill({ json: { ok: true } });
  }, { times: 1 });
  const work = post('work');
  try {
    await panel.locator('#confirmAction:disabled').waitFor();
    assert.equal(await panel.getAttribute('data-busy'), '1');
    assert(await main.evaluate((el) => {
      return !el.closest('[inert]') && !el.matches(':disabled');
    }));
    await page.keyboard.press('Escape');
    assert(await sub.isVisible());
  } finally {
    release();
    assert.equal((await work).sent.op, 'return');
  }
  await report.filter({ hasText: '已退回' }).waitFor();
  assert(await sub.isHidden() && await mounted.evaluate((el) => el.isConnected), '提交后应原位刷新本轮进度');
  await page.unroute('**/api/core?read=state*');
  await page.unroute('**/api/core?read=run*');

  await nav('specs');
  main = panel.locator('.dialog-main');
  sub = panel.locator('#subPanel');
  await loc('[data-do=newSpecCard]').click();
  await field('title').fill('合成额定工况');
  await field('body').fill(phrase);
  const { data: spec } = await post('capture');
  const tile = loc('#specTiles [data-card="' + spec.id + '"]');
  await openSpec(tile);
  await tile.locator('[data-do=card]').click();
  // A late edit response must not replace a newer withdrawal draft.
  const history = '**/api/core?read=history*';
  let releaseHistory;
  const held = new Promise((resolve) => { releaseHistory = resolve; });
  await page.route(history, async (route) => { await held; await route.continue(); }, { times: 1 });
  await Promise.all([page.waitForRequest(history), main.locator('[data-do=edit]').click()]);
  await main.locator('[data-do=retire]').click();
  const preset = sub.locator('.reason-chip').first();
  await preset.click();
  releaseHistory();
  await main.locator('[data-do=edit]:not([data-busy])').waitFor();
  assert.equal(await field('reason').inputValue(), await preset.innerText());
  await layout('right', main.locator('[data-clamp-key^="card:"]').filter({ hasText: phrase }), sub.locator('[name=reason]'));
  await preset.click();
  assert.equal(await sub.getAttribute('data-unsaved'), null);
  await page.keyboard.press('Escape');
  assert(await main.isVisible() && await sub.isHidden());
  await close();
  await tile.locator('[data-do=retire]').click();
  await loc('#panel.is-docked[data-subdock=right]').waitFor();
  assert.equal(await dialog.evaluate((el) => getComputedStyle(el, '::backdrop').backdropFilter), 'none');
  const preview = main.locator('.lineage');
  assert.match(await preview.innerText(), /K001 · 合成额定工况/);
  assert((await preview.innerText()).includes(phrase));
  await quote(tile.locator('.excerpt'));
  assert.equal(await field('reason').inputValue(), expected);
  for (const side of ['right', 'bottom', 'left']) {
    await dock(side);
    const [sheet, source] = await Promise.all([dialog.boundingBox(), tile.locator('.excerpt').boundingBox()]);
    assert(side === 'bottom' ? source.y + source.height <= sheet.y :
      side === 'left' ? sheet.x + sheet.width <= source.x : source.x + source.width <= sheet.x, '独立停靠遮挡原卡');
    await widths(side);
  }
  await dock('center');
  assert.equal(await loc('#panel.is-docked').count(), 0);
  assert.equal(await page.evaluate(() => localStorage.getItem('aw.subdock')), 'left');
  page.once('dialog', (d) => d.accept());
  await close();
  await tile.locator('[data-do=retire]').click();
  await loc('#panel.is-docked[data-subdock=left]').waitFor();
  await page.keyboard.press('Escape');
  assert.equal(await loc('#panel').getAttribute('data-subdock'), null);
  assert.equal(await loc('#panel.is-docked, #panel.has-subpanel').count(), 0);
  console.log('PASS 追问、退回、原文摘录与撤回保留阅读位置，三向停靠、原位刷新、划选引用及双色主题 320–1920px 布局正常');
}

async function checkArchCards(diagram, expected) {
  assert.equal(await diagram.locator('[style], [onclick], script, foreignObject').count(), 0);
  assert((await diagram.locator('svg').evaluate((svg) => svg.viewBox.baseVal.height)) > 430);
  const pads = await diagram.locator('.arch-pad title').allTextContents();
  assert.deepEqual(pads.filter((s) => /^P?GND\b/.test(s)).map((s) => s.split(' ')[0]), ['GND']);
  assert.equal(pads.filter((s) => /^PG\b/.test(s)).length, 1);
  const cards = await diagram.locator('.arch-svg-block').evaluateAll((els) => els.map((el) => {
    const { x, y, width } = el.querySelector('rect').getBBox();
    const title = el.querySelector('.arch-block-name');
    return { id: el.dataset.key, x, y, width, text: title.textContent, titleWidth: title.getBBox().width,
      lines: title.querySelectorAll('tspan').length };
  }));
  assert.equal(cards.length, expected.length);
  const byId = Object.fromEntries(cards.map((card) => [card.id, card]));
  for (const { id, name } of expected) {
    const card = byId[id];
    assert(card && card.width >= 158 && card.titleWidth <= card.width && card.lines >= 1 && card.lines <= 2, name);
    assert.equal(card.text.replace(/\s/g, ''), name.replace(/\s/g, ''), '模块名截断 ' + id);
  }
  return byId;
}

async function checkTps62088Diagram(loc, diagram, widths, topology) {
  const block = (id) => diagram.locator('.arch-svg-block[data-key=' + id + ']');
  const button = (key) => loc('.arch-schematic > .row [data-do=setArchEdgeMode][data-key=' + key + ']');
  const flows = diagram.locator('.arch-svg-flow'), captions = diagram.locator('.arch-flow-caption');
  const inspector = loc('#archBlockInspector');
  await block('arbiter').waitFor();
  const external = new Set(['input', 'feedback', 'inductor', 'output', 'load', 'pullup']);
  const internal = topology.blocks.filter(({ id }) => !external.has(id));
  assert.equal(internal.length, 12);
  const byId = await checkArchCards(diagram, internal);
  assert(byId.startup.x < 360 && byId.pwr.x > 560 && byId.startup.y === byId.pwr.y);
  assert(byId.pwr.y < byId.driver.y && byId.driver.y < byId.ocp.y && byId.ocp.y < byId.pg.y);
  assert(byId.reference.y < byId.ctrl.y && byId.ctrl.y < byId.mode.y && byId.mode.y < byId.arbiter.y);
  assert.match(await block('arbiter').textContent(), /广播|汇总|总线/);
  assert.equal(await flows.count(), 17);
  assert.equal(await flows.locator('path').count(), 17);
  assert.equal(await captions.count(), 17);
  assert.equal(await captions.locator('rect.arch-label-bg[rx="4"]').count(), 17);
  assert.equal(await captions.locator('text.arch-flow-label').count(), 17);
  assert.equal(await diagram.getAttribute('data-edge-mode'), 'trunk');
  assert.match(await button('trunk').innerText(), /精简主干/);
  assert.equal(await button('trunk').getAttribute('aria-pressed'), 'true');
  assert.equal(await button('all').getAttribute('aria-pressed'), 'false');
  const trunk = await diagram.locator('.arch-svg-flow[data-trunk=true]').count();
  assert(trunk >= 6 && trunk <= 10, '主干连线数量 ' + trunk);
  assert.equal(await diagram.locator('.arch-svg-flow[data-from=arbiter][data-trunk=false]').count(), 3);
  const edges = diagram.locator('.arch-svg-flow, .arch-flow-caption');
  assert(await edges.evaluateAll((els) => els.every((el) => el.dataset.trunk === 'true'
    ? Number(getComputedStyle(el).opacity) > 0
    : el.dataset.trunk === 'false' && getComputedStyle(el).opacity === '0' && getComputedStyle(el).pointerEvents === 'none')));

  await block('arbiter').click();
  await inspector.filter({ hasText: '保护与运行协调' }).waitFor();
  assert.equal(await diagram.locator('.arch-svg-block.is-active[data-key=arbiter]').count(), 1);
  assert.equal(await diagram.locator('.arch-svg-flow.is-active').count(), 7);
  assert.equal(await diagram.locator('.arch-flow-caption.is-active').count(), 7);
  assert(await diagram.locator('.arch-svg-flow.is-active path').evaluateAll((paths) =>
    paths.every((path) => parseFloat(getComputedStyle(path).strokeWidth) >= 2.8)));
  assert(await edges.evaluateAll((els) => els.every((el) => {
    const related = [el.dataset.from, el.dataset.to].includes('arbiter');
    const opacity = Number(getComputedStyle(el).opacity);
    return el.classList.contains('is-active') === related &&
      (related ? opacity === 1 : opacity <= (el.matches('.arch-flow-caption') ? 0 : .12));
  })), '选中保护协调模块后应显示全部相关信号并隐藏无关标签');
  assert.equal(await diagram.getAttribute('data-edge-mode'), 'trunk');
  await inspector.getByRole('button', { name: '取消选中' }).click();
  assert.equal(await diagram.locator('.is-active').count(), 0);
  await button('all').click();
  assert.equal(await button('all').getAttribute('aria-pressed'), 'true');
  assert.equal(await diagram.getAttribute('data-edge-mode'), 'all');
  assert(await edges.evaluateAll((els) => els.every((el) => Number(getComputedStyle(el).opacity) > 0)));
  const collisions = await diagram.evaluate((wrap) => {
    const issues = [], labels = [...wrap.querySelectorAll('.arch-label-bg')].map((el) => el.getBoundingClientRect());
    const cards = [...wrap.querySelectorAll('.arch-svg-block')].map((el) => [el.dataset.key, el.querySelector('rect').getBBox()]);
    for (const [i, a] of labels.entries()) {
      for (const [j, b] of labels.entries()) {
        if (i < j && a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height)
          issues.push('标签重叠 ' + i + '/' + j);
      }
    }
    // Query the browser's actual paths in SVG user units, independently of the router's bend representation.
    for (const path of wrap.querySelectorAll('.arch-svg-flow path')) {
      const { from, to } = path.parentNode.dataset, length = path.getTotalLength();
      let previous = path.getPointAtLength(0);
      for (let d = 1; d < length; d++) {
        const { x, y } = path.getPointAtLength(d);
        if (Math.abs(x - previous.x) + Math.abs(y - previous.y) > 1.01) {
          issues.push(from + '→' + to + ' 非正交'); break;
        }
        previous = { x, y };
        const hit = cards.find(([, r]) => x > r.x && x < r.x + r.width && y > r.y && y < r.y + r.height);
        if (hit) { issues.push(from + '→' + to + ' 穿过 ' + hit[0]); break; }
      }
    }
    return issues;
  });
  assert.deepEqual(collisions, []);
  await widths(false);
  await block('pwr').click();
  await inspector.filter({ hasText: '同步 MOSFET 功率级' }).waitFor();
  assert.doesNotMatch(await inspector.innerText(), /输入电源与 CIN|外部电感 L/);
  assert.equal(await diagram.getAttribute('data-edge-mode'), 'all');
  await button('trunk').click();
  assert.equal(await diagram.getAttribute('data-edge-mode'), 'trunk');
}

async function twoTierArchitectureAndSmallCards({ page, loc, nav, panel, field, post, read, project, topologies }) {
  // Replay only this desk's two-tier contract. Other desks still exercise the service directly.
  const snapshot = await read('state', ''), versions = [], documents = [];
  const phrase = 'VIN = 5 V，负载 = 2 A', quote = '检查死区时间与导通延迟', risk = '轻载纹波需补仿真';
  const step = { id: 'W-001', rev: 3, worker: 'architect', state: 'done', phase: 'work',
    history: [{ kind: 'result', version: 1, text: phrase }], goal: '列出芯片模块', context: '', coreRefs: [] };
  const check = { ...step, id: 'W-002', rev: 5, worker: 'tech_challenge', phase: 'check', summaryPaused: true };
  const run = { id: 'R-001', flow: 'design', task: '降压转换器系统规划', accept: '列出风险与工况', goalRev: 1,
    updated: Date.now(), done: 2, state: 'review', reasons: [], stale: false, steps: [step, check],
    deliveryTarget: '', summaryPaused: true, pausedCheckId: check.id, pausedCheckRev: check.rev };
  const topology = {
    title: '降压芯片典型应用', application: { vin: '2.4~5.5V', vout: '1.8V / 2A', fsw: '4MHz',
      inductor: 'L = 0.47µH', cout: 'COUT = 22µF', feedback: 'FB / VOS 采样' },
    pins: [{ name: 'VIN', side: 'left', kind: 'power', desc: '输入电源' },
      { name: 'SW', side: 'right', kind: 'sw', desc: '开关节点' }],
    blocks: [{ id: 'ctrl', name: '控制环', group: 'control', summary: '比较反馈电压', signals: ['VOS', 'PWM'] },
      { id: 'pwr', name: '功率级与驱动', group: 'power', summary: 'HS/LS 死区 <驱动>', signals: ['VIN', 'SW', 'PGND'] }],
    flows: [{ from: 'ctrl', to: 'pwr', label: 'PWM_DRV', kind: 'control' }],
  };
  const columns = Array.from({ length: 20 }, (_, i) => '模块接口与时序' + i);
  const body = ['# 系统边界', '## 功率级与驱动', phrase, '', quote, '', '### 端口矩阵', '| ' + columns.join(' | ') + ' |',
    '|' + ' --- |'.repeat(columns.length), '|' + ' **SW** |'.repeat(columns.length),
    '#### 约束', '> 校核 `VIN` 上限', '- 额定输入', '- 最小输入', '1. 复核', '2. 记录',
    '## 控制环', '<img src=x onerror="invalid()">', '', '```text', 'SW < VIN', '```'].join('\n');
  const fence = '\n```aw-topology\n' + JSON.stringify(topology) + '\n```';
  const initial = { title: run.task, status: 'needs_verify', markdown: body + fence, cleanMarkdown: '',
    openRisks: [risk], topology, goalRev: 1, refs: [], runId: run.id, jobId: step.id, jobVersion: 1 };
  await page.route('**/api/core?read=state*', (route) => new URL(route.request().url()).searchParams.get('after')
    ? route.fulfill({ status: 204 }) : route.fulfill({ json: { ...snapshot, runs: [run], architectures: versions } }));
  await page.route('**/api/core?read=run*', (route) => route.fulfill({ json: run }));
  await page.route('**/api/core?read=architecture*', (route) => {
    const query = new URL(route.request().url()).searchParams;
    const rev = Number(query.get('rev')) || versions.length;
    if (query.get('project') !== project) return route.fulfill({ status: 400, json: { error: '项目不一致' } });
    return route.fulfill({ json: { ok: true, projectId: project, currentRev: versions.length,
      versions, architecture: documents[rev - 1] || null } });
  });
  await page.route(/\/api\/core\??$/, (route) => {
    const d = route.request().postDataJSON(), ok = (result) => route.fulfill({ json: { ok: true, ...result } });
    if (d.action === 'work' && d.op === 'continueSummary') {
      run.summaryPaused = check.summaryPaused = false;
      run.state = 'done';
      return ok({});
    }
    if (d.action === 'publishRunArchitecture' || d.action === 'saveArchitecture') {
      const rev = versions.length + 1, at = Date.now();
      const architecture = { ...initial, rev, at, ...(d.action === 'saveArchitecture' ? {
        title: d.title, markdown: d.markdown, cleanMarkdown: d.markdown.replace(fence, ''), topology: d.topology,
        reason: d.reason, status: 'manual',
      } : {}) };
      const { markdown, cleanMarkdown, topology, openRisks, refs, ...meta } = architecture;
      versions.unshift({ ...meta, chars: markdown.length, blockCount: topology.blocks.length, riskCount: openRisks.length });
      documents.push(architecture);
      return ok({ rev, architecture, replayed: false });
    }
    if (d.action === 'distillArchitectureCards') {
      const card = { id: 'K-001', code: 'K001', title: '额定输入下的死区核查', rev: 1, kind: 'lesson' };
      snapshot.cards.push({ ...card, state: 'draft', origin: 'worker', excerpt: d.text, at: Date.now(), tags: [] });
      snapshot.version++;
      return ok({ source: 'template', engine: '合成样本', count: 1, cards: [card] });
    }
    if (d.action === 'planTask') return ok({ source: 'ai', engine: '合成样本',
      plan: { flow: 'technical', task: '整理工况', workers: [], deliveryTarget: 'architecture' } });
    if (d.action === 'preview') {
      const { task, flow, deliveryTarget, budget } = d.spec;
      const steps = (flow === 'distill' ? ['knowledge'] : ['feasibility', 'tech_challenge', 'knowledge']).map((worker) =>
        ({ worker, goal: task, used: 300, budget, selected: [], omitted: [], modelLabel: '离线', resolvedModel: { provider: 'codex' } }));
      return ok({ project: projectName, goalRev: 1, version: snapshot.version, task, flow, deliveryTarget, steps,
        count: steps.length, enabled: false, digest: 'sample', model: '离线', maxCalls: 18, blockers: [], warnings: [], systemRoots: [] });
    }
    return route.fallback();
  });

  assert.deepEqual(await loc('#nav [data-key]').evaluateAll((els) => els.map((el) => el.dataset.key)),
    lifecycleKeys);
  assert.match(await loc('#outputs').innerText(), /尚无项目架构稿/);
  const count = loc('#nav [data-key=arch] .sideCount'), close = () => panel.locator('.actions [data-do=close]').click();
  assert.equal(await count.count(), 0);
  await nav('flow');
  await loc('[data-do=refresh]').click();
  await loc('.flow-rail [data-do=selectFlowRun][data-key="R-001"]').click();
  await loc('#flowReader [data-do=publishRunArch][data-key="R-001"]').waitFor();
  await loc('#flowReader [data-key="W-002|continueSummary"]').filter({ hasText: '直接继续汇总' }).waitFor();
  assert.equal(await panel.count(), 0);
  await nav('arch');
  await loc('[data-do=newArchFlow]').filter({ hasText: '发起全芯片系统架构规划' }).waitFor();
  await loc('[data-do=publishRunArch]').filter({ hasText: '将已完成岗位成果先汇入项目架构' }).waitFor();
  const release = loc('[data-do=releasePausedRun]');
  assert.equal(await release.innerText(), '直接继续汇总并生成项目架构稿');
  for (const [target, caption] of [['cards', '直接继续汇总（原定产出：小型知识卡）'], ['architecture', '直接继续汇总并生成项目架构稿']]) {
    run.deliveryTarget = target;
    await loc('[data-do=refresh]').click();
    await release.filter({ hasText: caption }).waitFor();
  }
  const { sent: work } = await post('work', release);
  assert.deepEqual([work.id, work.rev, work.op, work.confirmed, work.note],
    [check.id, check.rev, 'continueSummary', true, '放行汇总生成系统项目架构稿，待验证风险保留在专章']);
  await release.waitFor({ state: 'hidden' });
  const promote = loc('[data-do=publishRunArch]').filter({ hasText: '导入至「项目架构」' });
  const { sent: imported } = await post('publishRunArchitecture', promote);
  assert.deepEqual([imported.projectId, imported.runId], [project, run.id]);
  const doc = loc('.arch-document'), selector = loc('#archRevSel'), diagram = loc('.arch-diagram-wrap');
  await doc.waitFor();
  assert.equal(await count.innerText(), 'V1');
  assert.match(await loc('#content').innerText(), /含待仿真验证项/);
  assert((await loc('#content').innerText()).includes(risk));
  await loc('#content').getByText('源自运行 · 查看各岗推导').click();
  await loc('#flowReader [data-step="W-001"]').waitFor();
  await nav('arch');
  await doc.waitFor();
  assert.equal(await diagram.locator('svg[viewBox="0 0 1040 430"]').count(), 1);
  assert.equal(await diagram.locator('.arch-wire[d^="M768 112H780a9"]').count(), 1);
  assert.match(await diagram.textContent(), /fSW · 4MHz/);
  assert.equal(await diagram.locator('[style], [onclick], script, foreignObject').count(), 0);
  assert.equal(await diagram.locator('.arch-svg-flow[data-trunk=true]').count(), 1);
  assert.equal(await doc.locator('img, [onerror], script').count(), 0);
  assert((await doc.innerText()).includes('<img src=x'));
  assert(!(await doc.innerText()).includes('aw-topology'));
  for (const el of ['h1[id]', 'h2[id]', 'h3[id]', 'h4[id]', '.audit-wrap table strong', 'pre.word', 'blockquote code', 'ul li', 'ol li'])
    assert(await doc.locator(el).count(), '未渲染 ' + el);
  const power = diagram.locator('.arch-svg-block[data-key=pwr]'), inspect = loc('#archBlockInspector');
  await power.locator('rect').first().click({ position: { x: 12, y: 12 } });
  await inspect.filter({ hasText: 'HS/LS 死区 <驱动>' }).waitFor();
  assert((await inspect.innerText()).includes('PGND'));
  assert.equal(await diagram.locator('.arch-svg-flow.is-active').count(), 1);
  await power.locator('rect').first().click({ position: { x: 12, y: 12 } });
  assert.equal(await power.getAttribute('aria-pressed'), 'false');
  assert.equal(await diagram.locator('.is-active').count(), 0);
  await inspect.filter({ hasText: '点击模块查看信号' }).waitFor();
  await diagram.locator('.arch-svg-block[data-key=ctrl]').press('Space');
  await inspect.filter({ hasText: '比较反馈电压' }).waitFor();
  await diagram.locator('.arch-svg-block[data-key=ctrl]').press('Enter');
  assert.equal(await diagram.locator('.is-active').count(), 0);
  await power.press('Enter');
  await inspect.locator('[data-do=distillArchBlock]').click();
  assert((await field('text').inputValue()).includes('HS/LS 死区 <驱动>'));
  await close();
  await doc.locator('[data-do=distillArchSection]').first().click();
  const section = await field('text').inputValue();
  assert(section.includes(phrase) && !section.includes('控制环') && !section.includes('aw-topology'));
  await close();
  await loc('[data-do=editArch]').click();
  assert.equal(await field('markdown').getAttribute('maxlength'), '96000');
  await field('title').fill('降压系统修订稿');
  await field('markdown').fill(body + '\n\n补充工况');
  await field('reason').fill('补充负载条件');
  const { sent: saved } = await post('saveArchitecture');
  assert.equal(saved.baseRev, 1);
  assert.deepEqual([saved.projectId, saved.title, saved.reason], [project, '降压系统修订稿', '补充负载条件']);
  assert.deepEqual(saved.topology, topology);
  await doc.filter({ hasText: '补充工况' }).waitFor();
  assert.equal(await count.innerText(), 'V2');
  assert.match(await loc('#content').innerText(), /人工修订版/);
  // A slow V1 response must not replace the V2 chosen while V1 was loading.
  const slow = '**/api/core?read=architecture*&rev=1';
  let unblock;
  const gate = new Promise((resolve) => { unblock = resolve; });
  await page.route(slow, async (route) => { await gate; await route.fallback(); }, { times: 1 });
  const delayed = page.waitForRequest(slow);
  await selector.selectOption('1');
  await delayed;
  const lateResult = page.waitForResponse(slow);
  try {
    await selector.selectOption('2');
    await loc('#archPage[aria-busy=false]').waitFor();
  } finally {
    unblock();
  }
  await (await lateResult).finished();
  await page.evaluate(() => new Promise(requestAnimationFrame));
  assert.equal(await selector.inputValue(), '2');
  assert((await doc.innerText()).includes('补充工况'));
  await selector.selectOption('1');
  await doc.filter({ hasText: phrase, hasNotText: '补充工况' }).waitFor();
  assert(await loc('.arch-toc a').evaluateAll((links) =>
    links.length >= 4 && links.every((a) => document.getElementById(a.hash.slice(1))?.matches('.arch-document .arch-section'))));

  async function widths(docked) {
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme });
      await loc('html[data-theme=' + colorScheme + ']').waitFor();
      for (const width of [320, 375, 768, 880, 881, 960, 961, 1280, 1920]) {
        await page.setViewportSize({ width, height: 900 });
        await page.evaluate(() => new Promise(requestAnimationFrame));
        const overflow = await loc('html, body, #content, .arch-reader, .arch-toc, .arch-document, #archBlockInspector, ' +
          '.arch-schematic, .arch-schematic > .row, .arch-diagram-wrap, ' +
          '#panel[open], #panel[open] :is(#panelBody,#panelForm,.dialog-main,.inside,.actions,.quote-tools)')
          .evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.id || el.className || el.tagName));
        assert.deepEqual(overflow, [], colorScheme + ' ' + width + 'px 项目架构横向溢出');
        const [toc, article, svg, table] = await Promise.all([loc('.arch-toc'), doc, diagram, doc.locator('.audit-wrap')]
          .map((el) => el.boundingBox()));
        if (width <= 960) assert(toc.y + toc.height <= article.y, '窄屏目录应在正文上方');
        for (const box of [svg, table]) assert(box.x >= 0 && box.x + box.width <= width, '局部滚动区超出视口');
        if (width === 320) assert(await doc.locator('.audit-wrap').evaluate((el) => el.scrollWidth > el.clientWidth));
        if (docked) {
          const paragraph = doc.getByText(phrase, { exact: true });
          await paragraph.evaluate((el) => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
          const visible = await paragraph.boundingBox();
          const sheet = await loc('#panel.is-docked').boundingBox();
          assert(visible.y >= 0 && (visible.x + visible.width <= sheet.x || sheet.x + sheet.width <= visible.x ||
            visible.y + visible.height <= sheet.y), '提炼面板遮挡正文 ' + width + 'px');
        }
      }
    }
    await page.setViewportSize({ width: 1540, height: 975 });
  }
  await widths(false);
  async function select(text) {
    const paragraph = doc.getByText(text, { exact: true });
    const { left, right, y } = await paragraph.evaluate((el) => {
      el.scrollIntoView({ block: 'center', behavior: 'instant' });
      const range = document.createRange();
      range.selectNodeContents(el);
      const box = range.getBoundingClientRect();
      return { left: box.left, right: box.right, y: box.y + box.height / 2 };
    });
    await page.mouse.move(left + 1, y);
    await page.mouse.down();
    await page.mouse.move(right - 1, y, { steps: 6 });
    await page.mouse.up();
    assert.equal(await page.evaluate(() => String(getSelection())), text);
  }
  await select(phrase);
  await loc('[data-do=distillArchCards]').click();
  await loc('#panel.is-docked').waitFor();
  assert.equal(await field('text').inputValue(), phrase);
  assert.equal(await field('text').getAttribute('maxlength'), '16000');
  const table = doc.locator('.audit-wrap').first();
  await table.focus();
  assert(await table.evaluate((el) => el === document.activeElement));
  await widths(true);
  for (const side of ['left', 'bottom', 'right']) {
    await panel.locator('[data-do=setSubDock][data-key=' + side + ']').click();
    await loc('#panel.is-docked[data-subdock=' + side + ']').waitFor();
    assert.equal(await field('text').inputValue(), phrase);
  }
  await select(quote);
  await panel.getByRole('button', { name: '＋ 引用选中原文' }).click();
  const { sent: distilled } = await post('distillArchitectureCards');
  assert.deepEqual([distilled.projectId, distilled.rev, distilled.sourceLabel, distilled.text],
    [project, 1, '项目架构 V1', phrase + '\n' + quote]);
  await loc('#toast').filter({ hasText: '已提炼 1 张小型知识卡寄入「知识库」待核区' }).waitFor();
  await loc('[data-do=archDrafts]').click();
  await loc('#filters [data-key=draft][aria-pressed=true]').waitFor();
  await loc('#tiles [data-card="K-001"]').waitFor();
  await nav('home');
  assert.match(await loc('#outputs').innerText(), /V2 · 降压系统修订稿/);
  assert.match(await loc('#outputs').innerText(), /最近模块经验/);
  await loc('#outputs').getByText('查看项目架构 →').click();
  await loc('[data-do=newArchFlow]').click();
  const target = (key) => loc('#flowDetailPanel [name=deliveryTarget][value=' + key + ']');
  assert(await target('architecture').isChecked());
  assert.equal(await loc('[name=flow]:checked').inputValue(), 'design');
  assert.equal(await loc('[name=researcher]').inputValue(), 'feasibility');
  assert.deepEqual(await loc('[name=workers]:checked').evaluateAll((els) => els.map((el) => el.value).sort()),
    ['architect', 'rd_budget', 'rd_interface']);
  const task = loc('#flowDetailPanel [name=task]');
  await loc('#roughIdea').fill('');
  await task.fill('核对死区时间');
  await loc('[name=workers][value=architect]').uncheck();
  assert(await target('cards').isChecked());
  await task.fill('顶层模块划分');
  assert(await target('architecture').isChecked());
  await task.fill('核对输入');
  await loc('#roughIdea').fill('整理工况');
  await loc('#draftPlanBtn').click();
  await loc('#planSummary [data-do=quickPreviewFlow]').waitFor();
  assert(await target('architecture').isChecked());
  async function preview(value, label) {
    const { sent } = await post('preview', loc('#preview'));
    assert.equal(sent.spec.deliveryTarget, value);
    assert((await panel.innerText()).includes(label));
    await close();
  }
  await preview('architecture', '产出归宿：项目架构（大文字量 + 原理图拓扑）');
  await target('cards').check();
  await task.fill('顶层框图');
  assert(await target('cards').isChecked());
  await preview('cards', '产出归宿：小型知识卡片 → 知识库');
  await target('architecture').check();
  await loc('[name=flow][value=distill]').check();
  assert(await target('architecture').isHidden());
  await preview('cards', '产出归宿：小型知识卡片 → 知识库');
  documents[0].topology = topologies.v1;
  documents[1].topology = topologies.v2;
  await nav('arch');
  await selector.selectOption('1');
  await diagram.locator('.arch-svg-block[data-key=m10]').waitFor();
  const modules = topologies.v1.blocks.filter(({ name }) => /^M(?:0[1-9]|10).*（\d+\/\d+）$/.test(name));
  assert.equal(modules.length, 10);
  await checkArchCards(diagram, modules);
  const connected = await diagram.locator('.arch-svg-flow').evaluateAll((els) =>
    [...new Set(els.flatMap((el) => [el.dataset.from, el.dataset.to]))].sort());
  assert.deepEqual(connected, modules.map((b) => b.id).sort(), 'V1 去除章节与表头后应连接全部 M01–M10');
  await diagram.locator('.arch-svg-block[data-key=prot]').press('Enter');
  await inspect.filter({ hasText: 'M08保护执行与仲裁' }).waitFor();
  assert.doesNotMatch(await inspect.innerText(), /七、状态机|验收表/);
  await selector.selectOption('2');
  await checkTps62088Diagram(loc, diagram, widths, topologies.v2);
  await loc('[data-do=editArch]').click();
  await field('reason').fill('仅修改说明，保留原始拓扑');
  const { sent: edited } = await post('saveArchitecture');
  assert.equal(edited.baseRev, 2);
  assert.deepEqual(edited.topology, topologies.v2, '渲染、选择及切换连线模式不得修改原始拓扑');
  await count.filter({ hasText: 'V3' }).waitFor();
  await nav('home');
  documents.at(-1).topology = { blocks: [], pins: [] };
  await nav('arch');
  await loc('.arch-schematic').filter({ hasText: '此版架构未附结构化典型应用拓扑' }).waitFor();
  assert.equal(await diagram.count(), 0);
  await nav('home');
  documents.at(-1).topology = { blocks: [null, {}, false], flows: {}, pins: 'unknown', application: null };
  await nav('arch');
  await loc('.arch-schematic .attn').filter({ hasText: '此版拓扑结构数据异常，已跳过框图渲染' }).waitFor();
  assert((await doc.innerText()).includes(phrase));
  assert.equal(await diagram.count(), 0);

  // Even a single remaining block (or none) must not bring discarded components back into the die.
  for (const internal of [[topology.blocks[0]], []]) {
    await nav('home');
    documents.at(-1).topology = { ...topology, blocks: [...internal,
      { id: 'inductor', name: '片外电感' }, { id: 'cout', name: '输出电容' }, { id: 'noise', name: '验收表' }],
      flows: [{ from: 'ctrl', to: 'inductor' }, { from: 'inductor', to: 'cout' }] };
    await nav('arch');
    await diagram.waitFor();
    assert.deepEqual(await diagram.locator('.arch-svg-block').evaluateAll((els) => els.map((el) => el.dataset.key)),
      internal.map((b) => b.id));
    assert.equal(await diagram.locator('.arch-svg-flow').count(), 0);
  }

  await nav('home');
  const linear = {
    title: 'LDO', application: { inductor: '待核', fsw: '5 MHz' },
    pins: [null, { name: 'VOUT', side: 'right' },
      ...Array.from({ length: 9 }, (_, i) => ({ name: 'IO' + i, side: 'right' }))],
    blocks: [null, { id: 'pwr', name: '线性调整管', signals: 'EN,VREF' },
      { id: 'ctrl', name: '误差放大器', signals: {} }],
    flows: [null, false, { from: 'ctrl', to: 'pwr', label: 42 }],
  };
  const longText = '# 多岗位架构稿\n\n' + '复核电源域。'.repeat(16005);
  Object.assign(documents.at(-1), { topology: linear, markdown: longText, cleanMarkdown: longText });
  await nav('arch');
  // A horizontal SVG path has a zero-height bounding box.
  await diagram.locator('.arch-wire[d="M768 112H1018"]').waitFor({ state: 'attached' });
  assert.equal(await diagram.locator('.arch-wire[d*="a9 9"]').count(), 0);
  assert.deepEqual(await diagram.locator('.arch-pad title').filter({ hasText: 'VOUT' }).allTextContents(), ['VOUT']);
  assert.equal(await diagram.locator('.arch-pad[x="762"][y="106"] title').textContent(), 'VOUT');
  assert(await diagram.locator('svg').evaluate((svg) => svg.viewBox.baseVal.height > 430));
  const labels = await diagram.locator('text').allTextContents();
  for (const name of ['VOUT', 'COUT', 'RLOAD', 'FB / VOS', 'PG']) assert(labels.includes(name), name);
  assert(!labels.some((s) => /^(?:L\b|fSW\b)/.test(s)));
  await power.press('Enter');
  assert.match(await inspect.innerText(), /VREF/);
  await inspect.locator('[data-do=distillArchBlock]').click();
  assert.match(await field('text').inputValue(), /EN · VREF/);
  await close();
  await loc('[data-do=editArch]').click();
  assert.equal(await field('markdown').getAttribute('maxlength'), String(longText.length));
  await field('markdown').fill(longText.slice(0, -1));
  const other = { ...snapshot.project, id: 'P-' + 'c'.repeat(32), name: '清单不可用' };
  snapshot.projects.push(other);
  const rescued = await post('saveArchitecture');
  assert.equal(rescued.sent.markdown, longText.slice(0, -1));
  await count.filter({ hasText: 'V4' }).waitFor();
  await power.press('Enter');
  const original = await power.elementHandle();
  await page.route('**/api/core?read=state*', (route) =>
    new URL(route.request().url()).searchParams.get('project') === other.id
      ? route.fulfill({ json: { ...snapshot, project: other } }) : route.fallback());
  let releaseReviews;
  const held = new Promise((resolve) => { releaseReviews = resolve; });
  await page.route('**/api/core?read=reviews*', async (route) => {
    if (new URL(route.request().url()).searchParams.get('project') !== other.id) return route.fallback();
    await held;
    await route.fulfill({ status: 503, headers: { 'Retry-After': '30' }, json: { error: '清单不可用' } });
  });
  try {
    // The earlier flow preview left an unsent task in this project.
    page.once('dialog', (dialog) => dialog.accept());
    await loc('#project').selectOption(other.id);
    await loc('#shell[inert]').waitFor();
    assert(await original.evaluate((el) => el.isConnected));
  } finally {
    releaseReviews();
  }
  await loc('body.offline #shell:not([inert])').waitFor();
  assert.equal(await loc('#project').inputValue(), project);
  assert(await original.evaluate((el) => el.isConnected && el.classList.contains('is-active')));
  assert.match(await inspect.innerText(), /线性调整管/);
  console.log('PASS 异常拓扑保留正文，LDO 直连与扩展引脚、长架构稿、跨项目读取失败保留选中模块');
  console.log('PASS 项目架构导入与升版、TPS62088 V1 十模块连通、V2 片内 12 模块与 17 路连线、主干与聚焦、双色 320–1920px 阅读与停靠提炼、双层产出归宿（隔离模拟回执）');
}

function seedRunBasis(snapshot, run) {
  const cards = Array.from({ length: 134 }, (_, i) => ({
    id: 'basis-' + i, code: 'K' + (500 + i), kind: 'lesson', library: 'project', projectId: snapshot.project.id,
    state: 'active', rev: 1, title: '项目依据 ' + i, tags: [], excerpt: '合成卡片', pinned: i === 0,
  }));
  snapshot.cards.push(...cards);
  cards[2].kind = 'target'; // Retrieved specs do not displace project experience in the relay.
  run.include = ['basis-0', 'basis-133'];
  run.steps[0].coreDynamicRefs = cards.slice(0, 70).map(({ id, rev }) => ({ id, rev }));
}
async function checkRunBasis(loc) {
  assert.equal(await loc('#flowForm [data-policy="basis-0"]').count(), 0, '自动常驻卡不占名额');
  const selected = await loc('#flowForm [data-policy]').evaluateAll((els) =>
    els.filter((e) => e.value === 'include').map((e) => e.dataset.policy));
  assert.equal(selected.length, 64);
  assert(!selected.includes('basis-2'));
  assert(selected.includes('basis-133') && selected.includes('basis-1') && !selected.includes('basis-69'));
}

async function staleArchitectureReview({ page, loc, nav, read, post, project }) {
  const snapshot = await read('state', '');
  const workers = ['feasibility', 'architect', 'rd_budget', 'rd_interface', 'tech_challenge', 'knowledge'];
  const steps = (offset) => workers.map((worker, i) => ({
    id: 'W-' + String(offset + i + 1).padStart(3, '0'), rev: 3, worker, goal: '核对模块边界', context: '', coreRefs: [],
    phase: worker === 'knowledge' ? 'summary' : worker === 'tech_challenge' ? 'check' : 'work',
    state: worker === 'knowledge' ? 'review' : 'done', open_findings: worker === 'knowledge', summaryPaused: false,
    history: [{ kind: 'result', version: 2, text: '合成交付，启动时序待验证。' }], resultHash: 'a'.repeat(64),
  }));
  const stale = { id: 'R-001', flow: 'design', task: '全芯片系统架构规划', accept: '列出风险与工况', goalRev: 1,
    updated: Date.now(), done: 5, state: 'review', summaryPaused: false, deliveryTarget: '', steps: steps(0),
    stale: true, reasons: ['规格已升版', '本轮已停止沿用旧依据'] };
  const fresh = { ...stale, id: 'R-002', task: '新版系统架构规划', deliveryTarget: 'architecture',
    steps: steps(6), stale: false, reasons: [] };
  const runs = [fresh, stale];
  seedRunBasis(snapshot, stale);
  const runSummary = (r) => ({ ...r, steps: r.steps.map(({ history, ...s }) =>
    ({ ...s, resultVersion: history.find((entry) => entry.kind === 'result')?.version || 0 })) });
  await page.route('**/api/core?read=state*', (route) => new URL(route.request().url()).searchParams.get('after')
    ? route.fulfill({ status: 204 }) : route.fulfill({ json: { ...snapshot, runs: runs.map(runSummary) } }));
  await page.route('**/api/core?read=run*', (route) => {
    const id = new URL(route.request().url()).searchParams.get('id');
    return route.fulfill({ json: runs.find((r) => r.id === id) });
  });
  await page.route(/\/api\/core\??$/, (route) => route.request().postDataJSON()?.action === 'publishRunArchitecture'
    ? route.fulfill({ json: { ok: true, rev: 1 } }) : route.fallback());

  await nav('flow');
  await loc('[data-do=refresh]').click();
  const row = (r) => loc('[data-do=selectFlowRun][data-key="' + r.id + '"]');
  const group = (r) => loc('.flow-rail section').filter({ has: row(r) }).locator('h3');
  assert.equal(await group(stale).innerText(), '历史作业 · 1');
  assert.equal(await group(fresh).innerText(), '待拍板 · 1');
  assert.equal(await loc('#nav [data-key=flow] .sideCount').innerText(), '1');
  await nav('arch');
  const subtitle = (r) => loc('#archPage .arch-run').filter({ hasText: r.task }).locator('small');
  assert.match(await subtitle(stale).innerText(), / · 基于目标 R1（导入后标为待按新版复查）$/);
  assert.doesNotMatch(await subtitle(fresh).innerText(), /导入后标为待按新版复查/);

  // Compare the version-only snapshot used by the importer against each full run in the reader.
  const samples = [
    ['queued', 'both', false], ['running', 'both', false], ['asking', 'both', false], ['waiting', 'both', false],
    ['stopped', 'none', false], ['done', 'distill', false], ['blocked', 'earlier', true],
    ['failed', 'summary', true], ['blocked', 'summary', true], ['stopped', 'summary', true],
  ].map(([state, result, publishable], index) => {
    const id = 'R-' + (100 + index), sample = steps(100 + index * 6);
    const prior = sample[0], last = sample.at(-1);
    for (const s of [prior, last]) {
      s.staleSource = true;
      if (result === 'none' || result === 'earlier' && s === last || result === 'summary' && s === prior) {
        Object.assign(s, { history: [], resultHash: '', state: 'stopped' });
      } else s.history[0].version = 1;
    }
    last.state = state;
    if (result === 'distill') last.phase = 'manual';
    const run = { ...stale, id, task: id + ' · 旧版成果', state, done: Number(prior.state === 'done'),
      flow: result === 'distill' ? 'distill' : 'design', steps: result === 'distill' ? [last] : [prior, last] };
    return { run, publishable };
  });
  runs.unshift(...samples.map(({ run }) => run));
  await nav('flow');
  await loc('[data-do=refresh]').click();
  await row(samples[0].run).waitFor();
  await nav('arch');
  await loc('.arch-run').first().waitFor();
  const imports = await loc('.arch-run [data-do=publishRunArch]').evaluateAll((els) => els.map((el) => el.dataset.key));
  await nav('flow');
  for (const { run, publishable } of samples) {
    assert.equal(imports.includes(run.id), publishable, run.id);
    await row(run).click();
    const reader = loc('#flowReader[data-runid="' + run.id + '"]');
    const final = reader.locator('[data-step="' + run.steps.at(-1).id + '"]');
    await final.waitFor();
    assert.equal(await reader.locator(':scope > .row [data-do=publishRunArch]').count(), Number(publishable), run.id);
    assert.equal(await final.locator('[data-do=publishRunArch]').count(), Number(publishable), run.id);
    assert.equal(await final.locator('[data-do=resume].primary').count(), Number(publishable), run.id);
    assert.equal(await final.locator('.hint').filter({ hasText: '本轮基于旧版依据' }).count(), Number(publishable));
    if (!run.steps.at(-1).history.length) assert.equal(await final.locator('[data-do=distillJobCards]').count(), 0);
  }
  await row(fresh).click();
  const review = loc('#flowReader [data-step="W-012"] > .buttonbar');
  await review.waitFor();
  assert.deepEqual(await review.locator('button').allTextContents(),
    ['追问', '退回修改', '下载本步网页', '🏛 存入项目架构（保留待验证风险）', '✨ 提炼小型知识卡']);

  await row(stale).click();
  const last = loc('#flowReader [data-step="W-006"]'), bar = last.locator(':scope > .hint.attn + .buttonbar');
  assert.equal(await last.locator(':scope > .hint.attn').innerText(),
    '本轮基于旧版依据（目标 R1 · 规格已升版；本轮已停止沿用旧依据），可带入下一轮按最新依据复查，或先存入项目架构再局部刷新。');
  assert.equal(await bar.locator('[data-do=resume].primary').innerText(), '↻ 带入下一轮按最新依据复查');
  assert.equal(await bar.locator('[data-do=publishRunArch]').innerText(), '🏛 先存入项目架构（标为待按新版复查）');
  const distill = bar.locator('[data-do=distillJobCards][data-key="W-006"][data-rev="2"]');
  assert.equal(await distill.innerText(), '✨ 提炼小型知识卡');
  assert.equal(await distill.getAttribute('data-sha'), stale.steps.at(-1).resultHash);
  const prior = loc('#flowReader [data-step="W-002"]');
  await prior.locator(':scope > summary').click();
  assert.deepEqual(await prior.locator(':scope > .buttonbar button').allTextContents(), ['下载本步网页', '✨ 提炼小型知识卡']);
  await bar.locator('[data-do=resume]').click();
  assert.equal(await loc('#flowForm [name=task]').inputValue(), stale.task);
  await checkRunBasis(loc);
  const target = loc('#flowForm [name=deliveryTarget]:checked');
  assert.equal(await target.inputValue(), 'architecture');
  // The inferred destination belongs to this draft even if the next round narrows its scope.
  await loc('#flowForm [name=task]').fill('仅复核启动时序');
  await loc('#flowForm [name=workers][value=architect]').uncheck();
  assert.equal(await target.inputValue(), 'architecture');

  await row(stale).click();
  const { sent } = await post('publishRunArchitecture', bar.locator('[data-do=publishRunArch]'));
  assert.deepEqual([sent.projectId, sent.runId], [project, stale.id]);
  await loc('#archPage').waitFor();
  console.log('PASS 旧版六步作业分组、续轮架构归宿、保留风险导入与提炼入口（隔离模拟回执）');
}

async function retryRouting({ page, loc, nav, panel, read }) {
  // Simulate previous attempts without dispatching work or spending model quota.
  const snapshot = await read('state', '');
  const step = { id: 'W-001', rev: 3, worker: 'architect', state: 'failed', history: [], coreRefs: [],
    goal: '复核全芯片设计', context: '', resolvedModel: { provider: 'codex', model: 'test-model', effort: 'xhigh', tier: 'priority' } };
  const run = { id: 'R-001', task: step.goal, flow: 'design', goalRev: 1, accept: '列出设计边界',
    updated: Date.now(), done: 0, state: 'failed', reasons: [], stale: false,
    steps: [step, { ...step, id: 'W-002', worker: 'design', state: 'stopped', resolvedModel: null }] };
  const stale = { ...run, id: 'R-002', stale: true, steps: [{ ...step, id: 'W-003' }] };
  const runs = [run, stale];
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: { ...snapshot, runs } }));
  await page.route('**/api/core?read=run*', (route) => route.fulfill({
    json: new URL(route.request().url()).searchParams.get('id') === run.id ? run : stale,
  }));
  await nav('flow');
  await loc('[data-do=refresh]').click();
  const open = (id) => loc('.flow-rail [data-do=selectFlowRun][data-key="' + id + '"]').click();
  const close = () => panel.locator('.actions [data-do=close]').click();
  const bar = (id) => loc('#flowReader [data-step="' + id + '"] .buttonbar');
  await open(stale.id);
  await bar('W-003').waitFor({ state: 'attached' });
  assert.equal(await bar('W-003').locator('[data-do=operate], [data-do=resume]').count(), 0);
  runs.pop();
  await loc('[data-do=refresh]').click();
  await loc('#flowReader[data-runid="' + run.id + '"]').waitFor();
  assert.equal(await loc('.flow-rail [data-do=selectFlowRun][aria-current]').getAttribute('data-key'), run.id);
  const resume = '带入下一轮（应用最新模型设置）';
  for (const id of ['W-001', 'W-002']) {
    await bar(id).getByRole('button', { name: '重试' }).waitFor();
    assert.equal(await bar(id).getByRole('button', { name: resume }).getAttribute('data-key'), run.id);
  }
  await bar(step.id).getByRole('button', { name: '重试' }).click();
  assert.equal(await panel.locator('.hint.attn').innerText(),
    '将按本步派工时冻结的模型配置（Codex · test-model · xhigh · priority）重新执行并消耗额度；若已在设置中更换模型或调低推理强度，请关闭此窗并点击「带入下一轮」。');
  assert(!await panel.locator('[name=confirm]').isChecked());
  await close();
  await open(run.id);
  await bar(step.id).getByRole('button', { name: resume }).click();
  assert.equal(await loc('#flowForm [name=task]').inputValue(), run.task);
  assert.equal(await loc('#flowForm [name=accept]').inputValue(), run.accept);
  console.log('PASS 失败及停止步骤可带入下一轮，重试提示冻结模型与额度，旧依据步骤隐藏操作');
}

async function contextBudget({ page, loc, nav, field, post, panel }) {
  await loc('#firstProject [name=name]').fill(projectName);
  await loc('#firstProject [name=goal]').fill('核对负载阶跃恢复。'.repeat(500));
  await post('project', loc('#firstProject button'));
  await loc('#captureText').waitFor();
  await nav('specs');
  async function activeSpec(kind, title, body) {
    await loc('[data-do=newSpecCard]').click();
    await field('kind').selectOption(kind);
    await field('title').fill(title);
    await field('body').fill(body);
    await field('active').check();
    const { data } = await post('capture');
    await loc('#specTiles [data-card="' + data.id + '"]').waitFor();
    return data.id;
  }
  const rule = await activeSpec('rule', '输入电压硬边界', '检查输入电压范围。'.repeat(150));
  const target = await activeSpec('target', '负载点纹波', '每个负载点均须记录纹波。'.repeat(650));
  const large = await activeSpec('target', '全工况记录', '各档负载均记录输出电流边界。'.repeat(1500));
  await nav('flow');
  const budget = loc('#budget'), policy = loc('select[data-policy="' + target + '"]');
  assert.equal(await budget.getAttribute('min'), '800');
  assert.equal(await budget.getAttribute('max'), '32000');
  assert.equal(await budget.inputValue(), '16000');
  await loc('#flowForm .notice-text').filter({ hasText: '项目目标、现行硬边界规则与固定卡均预设自动带入' }).waitFor();
  await loc('#flowForm summary').filter({ hasText: '本项目现行规格与硬边界标尺' }).click();
  assert.match(await loc('#flowForm .lineage').filter({ hasText: '输入电压硬边界' }).innerText(), /常驻必带/);
  assert.equal(await policy.inputValue(), 'auto');

  // Only the planner is simulated. Previews use the isolated service and real card revisions.
  const plan = { flow: 'design', task: '列出最坏工况。'.repeat(400), accept: '给出上下限。',
    workers: ['design'], include: [target] };
  await page.route(/\/api\/core\??$/, (route) => route.request().postDataJSON()?.action === 'planTask'
    ? route.fulfill({ json: { ok: true, source: 'ai', engine: '离线样本', plan } }) : route.fallback());
  await loc('#roughIdea').fill('核对纹波规格');
  await loc('#draftPlanBtn').click();
  const jump = loc('#planSummary [data-do=jumpFlowDetail]'), quick = loc('#planSummary [data-do=quickPreviewFlow]');
  await jump.waitFor();
  assert(await quick.isVisible());
  assert(await quick.evaluate((el) => el.getBoundingClientRect().bottom + window.scrollY <= window.innerHeight));
  assert.equal(await policy.inputValue(), 'include');
  const fitted = Number(await budget.inputValue());
  assert(fitted > 16000 && fitted <= 32000);
  const autoReady = await post('preview', quick);
  assert.equal(autoReady.sent.spec.budget, fitted);
  assert.deepEqual(autoReady.data.blockers, []);
  await panel.locator('.actions [data-do=close]').click();
  await jump.click();
  const task = loc('#flowDetailPanel [name=task]');
  assert(await task.evaluate((el) => el === document.activeElement));
  assert.equal(await task.inputValue(), plan.task);

  await budget.fill('2000');
  await policy.selectOption('exclude');
  await task.fill('复核输入电压。');
  const blocked = await post('preview', quick);
  assert.equal(blocked.sent.spec.budget, 2000);
  assert.deepEqual(blocked.sent.spec.exclude, [target]);
  assert.equal(blocked.data.blockers.length, 1);
  assert(blocked.data.requiredBudget > 2000);
  assert(!blocked.data.warnings.some((w) => w.includes('初始工作包未选入项目知识')));
  assert.match(blocked.data.blockers.join(' '), /共需(?:至少)?\s*\d+\s*字/);
  const raise = panel.locator('[data-do=raiseBudgetPreview]');
  await raise.waitFor();
  assert.equal(await panel.locator('#confirmAction').count(), 0);
  const raised = Number(await raise.getAttribute('data-key'));
  assert(raised > 2000 && raised <= 12000);
  const retry = await post('preview', raise);
  assert.deepEqual(retry.sent.spec, { ...blocked.sent.spec, budget: raised });
  assert.deepEqual(retry.data.blockers, []);
  const peak = Math.max(...retry.data.steps.map((step) => step.used));
  assert.equal(raised, Math.ceil((peak + 1200) / 500) * 500);
  assert(retry.data.steps.every((step) => step.selected.some((card) => card.id === rule)));
  const confirm = panel.locator('#confirmAction').filter({ hasText: '确认派工' });
  await confirm.waitFor();
  assert(await confirm.isDisabled());
  assert.equal(await raise.count(), 0);
  assert.equal(await budget.inputValue(), String(raised));
  await panel.locator('.actions [data-do=close]').click();
  await policy.selectOption('include');
  assert(Number(await budget.inputValue()) > raised, '一键上调后恢复自动预算');
  await loc('select[data-policy="' + large + '"]').selectOption('include');
  assert.equal(await budget.inputValue(), '32000');
  await budget.fill('2000');
  const overflow = await post('preview', quick);
  assert(overflow.data.blockers.some((msg) => Number(msg.match(/共需(?:至少)?\s*(\d+)\s*字/)?.[1]) > 32000));
  await panel.waitFor();
  assert.equal(await raise.count(), 0, '超过上限时不显示无效的上调按钮');
  console.log('PASS 常驻必带与方案自动扩容、首屏跳转、手动预算、一键重新预览及超上限提示');
}

async function projectAuditRouting({ page, loc, nav, field, post, panel }) {
  // Simulate out-of-module advice to check both the request scope and what the editor can apply.
  for (const [dest, action] of [['specs', 'newSpecCard'], ['memory', 'newCard']]) {
    const spec = dest === 'specs';
    await nav(dest);
    await loc('[data-do=' + action + ']').click();
    await field('body').fill('核对负载阶跃后的恢复时间');
    await page.route(/\/api\/core\??$/, (route) => route.fulfill({ json: {
      ok: true, source: 'template', verdict: 'clean', suggestedKind: spec ? 'lesson' : 'target',
      suggestedLibrary: spec ? 'personal' : 'project', libraryReason: spec ? '建议先作为本人备忘' : '',
      suggestedTags: ['规格基线', '恢复时间', '文档导入'],
    } }), { times: 1 });
    const { sent } = await post('analyzeKnowledge', loc('#auditCardBtn'));
    assert.deepEqual([sent.library, sent.pmicModule], ['project', dest]);
    const meta = await panel.locator('.audit-meta').innerText();
    assert(meta.includes(spec ? '设计经验' : '项目规格指标'));
    assert.doesNotMatch(meta, /undefined|本人/);
    await panel.locator('[data-do=applyAuditMeta]').click();
    assert.equal(await field('tags').inputValue(), '恢复时间');
    assert.equal(await field('kind').inputValue(), spec ? 'rule' : 'note');
    page.once('dialog', (dialog) => dialog.accept());
    await panel.locator('.actions [data-do=close]').click();
  }
  await nav('specs');
  await loc('[data-do=newSpecCard]').click();
  await field('kind').selectOption('target');
  await field('title').fill('输出纹波规格标尺');
  await field('body').fill('输出纹波 ≤ 10 mV');
  await field('scope').fill('VIN=5V, IOUT=3A');
  await field('active').check();
  await post('capture');
  await nav('memory');
  await loc('[data-do=newCard]').click();
  await field('kind').selectOption('lesson');
  await field('title').fill('低 ESR 纹波抑制经验');
  await field('body').fill('双相交错与低 ESR 电容下输出纹波 ≤ 10 mV');
  await page.route(/\/api\/core\??$/, (route) => route.fulfill({ json: {
    ok: true, source: 'template', verdict: 'conflict', suggestedKind: 'lesson', suggestedLibrary: 'project',
  } }), { times: 1 });
  await post('analyzeKnowledge', loc('#auditCardBtn'));
  await panel.locator('.audit-result.needs-detail').waitFor();
  assert(await field('confirmConflict').isVisible() && !await field('confirmConflict').isChecked());
  await field('confirmConflict').check();
  await field('scope').fill('VIN=5V, IOUT=3A');
  assert(!await field('confirmConflict').isChecked());
  await field('source').fill('D:\\sim\\ripple_check.csv');
  await field('active').check();
  await loc('#confirmAction').click();
  await loc('#panelError').filter({ hasText: '再重新核验' }).waitFor();
  const liveAudit = await post('analyzeKnowledge', loc('#auditCardBtn'));
  assert.deepEqual([liveAudit.sent.pmicModule, liveAudit.data.verdict, liveAudit.data.combined], ['memory', 'clean', null]);
  await loc('#cardConflictOverride').waitFor({ state: 'hidden' });
  const savedLesson = await post('capture');
  assert.equal(savedLesson.sent.state, 'active');
  await loc('#libraryFilters [data-key=project]').click();
  await loc('#filters [data-key=all]').click();
  assert.equal(await loc('#kindSel').count(), 0);
  await loc('#memCatFilters [data-do=memKindFilter][data-key=""]').click();
  await loc('#tiles [data-card="' + savedLesson.data.id + '"]').waitFor();
  console.log('PASS 项目查重携带所属模块，真实后端跨模块查重不死锁且清理基线标签');
}

async function failedProjectSwitch({ page, loc, post, read, project }) {
  const snapshot = await read('state'), second = 'P-' + 'd'.repeat(32);
  snapshot.projects.push({ ...snapshot.project, name: '临时不可用的项目', id: second });
  const route = '**/api/core?read=state*';
  await page.route(route, (r) => new URL(r.request().url()).searchParams.get('project') === second
    ? r.fulfill({ status: 503, headers: { 'Retry-After': '30' }, json: { error: '切换失败' } })
    : r.fulfill({ json: snapshot }));
  await loc('[data-do=refresh]').click();
  await loc('#project option[value="' + second + '"]').waitFor({ state: 'attached' });
  const box = loc('#captureText'), before = '切换前草稿', after = before + '，断线后补充工况';
  await box.fill(before);
  page.once('dialog', (d) => d.accept());
  await loc('#project').selectOption(second);
  await loc('body.offline #shell:not([inert])').waitFor();
  assert.equal(await loc('#project').inputValue(), project);
  assert.equal(await box.inputValue(), before);
  await box.fill(after);
  await box.blur();
  snapshot.version++;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await loc('body:not(.offline) #captureText').waitFor();
  assert.equal(await box.inputValue(), after);
  await page.unroute(route);
  const { sent } = await post('capture', loc('#saveNote'));
  assert.deepEqual([sent.projectId, sent.body, sent.state], [project, after, 'draft']);
  console.log('PASS 切换失败后继续编辑，恢复轮询保留随手记并提交至原项目');
}

async function quickNoteAndDeferredRefresh({ page, loc, nav, field, post, read, panel }) {
  const body = '开关节点振铃是否与探头接地有关?';
  const [suggestion] = await Promise.all([
    page.waitForResponse((res) => new URL(res.url()).pathname === '/api/core' &&
      res.request().method() === 'POST' && res.request().postDataJSON().action === 'suggest'),
    loc('#captureText').fill(body),
  ]);
  assert.equal((await suggestion.json()).kind, 'question');
  await loc('#captureHint').filter({ hasText: '设计随手记' }).waitFor();
  assert.equal(await loc('#saveNote').textContent(), '存为待核知识');
  await loc('#captureForm [data-do=organize]').click();
  assert.deepEqual(await optionValues(field('kind')), knowledgeKinds);
  assert.equal(await field('kind').inputValue(), 'note');
  assert.deepEqual(await field('library').evaluateAll((inputs) => inputs.map((i) => i.value)), ['project', 'personal']);
  await panel.locator('.actions [data-do=close]').click();
  const { sent, data } = await post('capture', loc('#saveNote'));
  assert.deepEqual([sent.kind, sent.state, sent.body], ['note', 'draft', body]);
  const saved = (await read('history', data.id)).history.at(-1);
  assert.deepEqual([saved.library, saved.kind, saved.state], ['project', 'note', 'draft']);
  await loc('.inbox-card h3 [data-do=pendingCards]').waitFor();
  await nav('specs');
  assert.equal(await loc('#specTiles [data-card]').count(), 0);
  await nav('memory');
  const tile = loc('#tiles [data-card="' + data.id + '"]');
  await tile.filter({ hasText: '设计随手记' }).waitFor();
  console.log('PASS 快速记录问句保留工程知识类型和两种归属，保存为项目随手记待核稿');

  // Another window verifies the note while this editor is open. Defer replacing the deck until close.
  const state = await read('state', ''), mounted = await loc('#memDeckPanel').elementHandle();
  const draft = loc('#filters [data-key=draft]');
  assert.equal(await draft.innerText(), '待核 1');
  await loc('[data-do=newCard]').click();
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: {
    ...state, version: state.version + 1, cards: [{ ...state.cards[0], rev: 2, state: 'active' }],
  } }), { times: 1 });
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await tile.filter({ hasText: 'R2' }).waitFor();
  assert.match(await tile.textContent(), /R2/);
  assert.equal(await draft.innerText(), '待核 0');
  assert(await mounted.evaluate((el) => el.isConnected));
  await panel.locator('.actions [data-do=close]').click();
  assert(!await mounted.evaluate((el) => el.isConnected), '关闭弹窗时应立即完成 pendingRender 并重新挂载知识库');
  assert.equal(await draft.innerText(), '待核 0');
  console.log('PASS 弹窗内后台刷新知识列表及待核计数，关闭后立即完成延迟渲染');
}

async function assertDraftConversion({ field, panel }) {
  await field('active').waitFor({ state: 'attached' });
  for (const name of ['active', 'shared']) {
    if (name === 'shared' && !await field(name).count()) continue;
    assert(await field(name).isDisabled(), name + ' 必须锁定');
    assert(!await field(name).isChecked(), name + ' 不应默认勾选');
  }
  assert((await panel.innerText()).includes('转化首次保存统一存为待核草稿且不自动共享'));
}

const recheckPrefix = '[原项目卡状态：待核或需复查 · 复用前须重新核验]\n';

async function conversionGuards(ui) {
  const { page, loc, nav, field, panel, post, read, project } = ui;
  await nav('memory');
  const id = await seedCard(ui);
  const tile = loc('#tiles [data-card="' + id + '"]');
  const state = await read('state', ''), stateRoute = '**/api/core?read=state*';
  const close = () => panel.locator('.actions [data-do=close]').click();
  const absorb = async () => {
    await openMem(tile);
    await tile.locator('[data-do=absorbCard]').click();
  };
  // Only replace the displayed project title. Keep the server's card history and editor real.
  let snapshot = state;
  await page.route(stateRoute, (route) => route.fulfill({ json: snapshot }));
  async function replay(name, cards = state.cards) {
    snapshot = { ...state, project: { ...state.project, name }, cards };
    await loc('[data-do=refresh]').click();
    await page.waitForFunction((name) => document.querySelector('#breadcrumb b').title === name &&
      !document.querySelector('[data-do=refresh]').dataset.busy, name);
  }
  // Hold a stale poll in flight while a newer search result forces a second snapshot.
  let releasePoll;
  const held = new Promise((resolve) => { releasePoll = resolve; });
  await page.route(stateRoute, async (route) => {
    await held;
    await route.fulfill({ json: state });
  }, { times: 1 });
  await Promise.all([page.waitForRequest(stateRoute), page.evaluate(() => window.dispatchEvent(new Event('online')))]);
  snapshot = { ...state, version: state.version + 1, cards: [{ ...state.cards[0], rev: 2 }] };
  const searchRoute = '**/api/core?read=search*';
  await page.route(searchRoute, (route) => route.fulfill({ json: { ids: [id], version: snapshot.version } }));
  try {
    await loc('#lookup').fill('负载阶跃');
    await loc('#lookup').evaluate((input) => input.setSelectionRange(2, 2));
    await tile.filter({ hasText: 'R2' }).waitFor();
    assert.deepEqual(await loc('#lookup').evaluate((input) =>
      [input === document.activeElement, input.value, input.selectionStart, input.selectionEnd]), [true, '负载阶跃', 2, 2]);
  } finally {
    releasePoll();
  }
  await page.unroute(searchRoute);
  await loc('#lookup').fill('');
  console.log('PASS 检索先收到新版时刷新知识列表并保留输入焦点');
  const privateNames = ['PMIC(/home/user/buck)', 'PMIC【/tmp/a】', '核对“/scratch/a.txt”', '验证/users/demo',
    '/etc/passwd', '/data/sim/a.scs', '/home/u/x', '/boot/grub', '/run/user/logs', '/chips/buck.scs',
    '板级/opt/tool', '../secret', './local', 'PMIC-//nas/share/', '\\\\nas\\share', 'D:/work', 'D:\\work',
    '～／test', '$HOME/work', '%LAB_ROOT%/work', '10% %25252Fhome/user', '％２Ｆｍｎｔ／test',
    'AW12@demo', 'AKIA' + '1'.repeat(16), 'ASIA' + '2'.repeat(16), 'sk-abcdefgh', 'github_pat_12345678',
    'ghp_abcdefgh', 'xoxb-abcdefgh', 'AIza' + 'x'.repeat(24), 'bearer demo', 'PRIVATE KEY',
    ...['access_token', 'refresh_token', 'session_id', 'thread_id', 'proof', 'receipt', 'awdesk_1'].map((key) => key + '=demo'),
    '模型回执', '测试执行回执', '私钥', 'X-AW-Session'];
  const safeNames = ['增益比 A:/B', '比例 W:/L」', '检查 /TOP/X1/M0', '占空比 50%',
    '1.5A /2.5A', '0.08Ω /0.04Ω', '\n/BOOT', '/RUN /SYS /DATA /SYSTEM /EXPORT'];
  for (const name of [...privateNames, ...safeNames]) {
    await replay(name);
    await absorb();
    const expected = safeNames.includes(name) ? name : project.slice(0, 10);
    assert.equal(await field('source').inputValue(), lesson.source + '\n源自项目《' + expected + '》· K001@r1', name);
    await close();
  }
  // History can also report an active but stale card. Never duplicate or split the warning.
  const history = await read('history', id);
  for (const scope of ['😀'.repeat(1000), recheckPrefix + '室温']) {
    const stale = { ...history.history.at(-1), stale: true, scope };
    await page.route('**/api/core?read=history*', (route) => route.fulfill({ json: { ...history, history: [stale] } }), { times: 1 });
    await absorb();
    const marked = await field('scope').inputValue();
    assert(marked.startsWith(recheckPrefix) && marked.length <= 2000 && marked.isWellFormed());
    assert.equal(marked.split(recheckPrefix).length, 2);
    assert.match(await panel.locator('.hint.attn').innerText(), /重新核验/);
    await close();
  }
  console.log('PASS 来源脱敏与安全比例、连续解码、组装后的回执边界、需复查标识与长度上限');

  // Reproduce a client still displaying r1 after the server has advanced to r2.
  await page.unroute(stateRoute);
  await tile.locator('[data-do=card]').first().click();
  await panel.locator('[data-do=edit]').click();
  await field('reason').fill('核对第二版');
  await field('body').fill(lesson.body + extra);
  await post('revise');
  await tile.filter({ hasText: 'R2' }).waitFor();
  await page.route(stateRoute, (route) => route.fulfill({ json: state }), { times: 1 });
  await loc('[data-do=refresh]').click();
  await tile.filter({ hasText: 'R1' }).waitFor();
  await absorb();
  assert.equal(await field('body').inputValue(), lesson.body + extra);
  const preset = panel.locator('[data-reason-chip]').first();
  assert.equal(await panel.getAttribute('data-unsaved'), null);
  await preset.click();
  assert.equal(await panel.getAttribute('data-unsaved'), '1');
  await preset.click();
  assert.equal(await field('reason').inputValue(), '');
  assert.equal(await panel.getAttribute('data-unsaved'), null);
  const { sent, data } = await post('convertKnowledgeCard');
  assert.deepEqual([sent.sourceRev, sent.targetLibrary, sent.cardId], [2, 'personal', id]);
  assert.equal((await read('history', data.id)).history.at(-1).body, lesson.body + extra);
  await loc('#tiles [data-card="' + data.id + '"]').waitFor();
  console.log('PASS 缓存 R1、历史 R2 时自动刷新并按 R2 转化，普通保存沿用一键转化接口');

  await nav('flow');
  const values = { task: '核对负载瞬态', accept: '对比输入输出', tags: '电源', budget: '4800' };
  for (const [name, value] of Object.entries(values)) await loc('#flowForm [name=' + name + ']').fill(value);
  await loc('#roughIdea').fill('派工草稿');
  const policy = (key) => loc('[data-policy="' + key + '"]');
  await policy(id).evaluate((select) => { select.closest('details').open = true; });
  await policy(id).selectOption('include');
  assert.equal(await policy(data.id).count(), 0);
  await nav('memory');
  await loc('#libraryFilters [data-key=personal]').click();
  await openMem(loc('#tiles [data-card="' + data.id + '"]'));
  await loc('#tiles [data-card="' + data.id + '"] [data-do=source]').click();
  await loc('.ck-inspector [data-ck=verify]').click();
  await field('reason').fill('合成条件复核');
  await field('active').check();
  await post('revise');
  await panel.waitFor({ state: 'hidden' });
  await loc('#knowledgeDrawer .ck-close').click();
  await nav('flow');
  await policy(data.id).waitFor({ state: 'attached' });
  assert.equal(await policy(id).inputValue(), 'include');
  for (const [name, value] of Object.entries(values)) assert.equal(await loc('#flowForm [name=' + name + ']').inputValue(), value);
  assert.equal(await loc('#roughIdea').inputValue(), '派工草稿');
  const unusual = 'K" data-extra="demo';
  await page.route(stateRoute, (route) => route.fulfill({ json: snapshot }));
  await replay('核对引号', [{ ...state.cards[0], id: unusual }]);
  assert.equal(await loc('[data-policy]').getAttribute('data-policy'), unusual);
  assert.equal(await loc('[data-extra]').count(), 0);
  await page.unroute(stateRoute);
  console.log('PASS 追溯抽屉核验后返回派工，保留任务、预算、指定依据和想法，特殊字符保留为属性值');
}

async function conversions(ui) {
  const { loc, nav, field, post, read, project } = ui;
  await nav('memory');
  const k = await seedCard(ui);
  const tile = (id) => loc('#tiles [data-card="' + id + '"]');
  async function convert(cardId, targetLibrary, code) {
    await assertDraftConversion(ui);
    if (targetLibrary === 'project') {
      const provenance = '源自本人知识 M001@r1', text = await field('source').inputValue();
      assert.match(await ui.panel.locator('.hint.attn').innerText(), /重新核验/);
      assert(text.endsWith(provenance));
      assert.equal(text.split(provenance).length, 2);
    }
    const { sent, data } = await post('convertKnowledgeCard', loc('#convertKnowledgeCard'));
    assert.deepEqual(sent, { action: 'convertKnowledgeCard', projectId: project, cardId, targetLibrary,
      sourceRev: 1, requestId: sent.requestId });
    assert.deepEqual([data.code, data.state, data.library, data.rev], [code, 'draft', targetLibrary, 1]);
    await loc('#toast').filter({ hasText: code }).waitFor();
    if (await loc('#knowledgeDrawer[aria-hidden=false]').count()) await loc('#knowledgeDrawer .ck-close').click();
    await tile(data.id).waitFor();
    const card = (await read('history', data.id)).history.at(-1);
    assert.equal(card.state, 'draft');
    assert.deepEqual(card.refs, []);
    assert(!card.shared);
    return data.id;
  }
  await openMem(tile(k));
  await tile(k).locator('[data-do=absorbCard]').click();
  const m = await convert(k, 'personal', 'M001');
  await openMem(tile(m));
  await tile(m).locator('[data-do=promoteCard]').waitFor();
  await tile(m).locator('[data-do=source]').click();
  await loc('.ck-inspector [data-ck=promote]').click();
  const copy = await convert(m, 'project', 'K002');
  await openMem(tile(copy));
  await tile(copy).locator('[data-do=source]').click();
  await loc('.ck-inspector [data-ck=absorb]').click();
  await field('body').waitFor();
  assert((await field('source').inputValue()).includes('K002@r1'));
  assert((await field('scope').inputValue()).startsWith(recheckPrefix));
  assert.match(await ui.panel.locator('.hint.attn').innerText(), /重新核验/);
  await loc('#panel .actions [data-do=close]').click();
  await loc('#knowledgeDrawer .ck-close').click();
  await tile(k).locator('[data-do=card]').first().click();
  await loc('#panel [data-do=absorbCard]').click();
  await field('body').waitFor();
  assert.equal(await field('kind').inputValue(), 'lesson');
  for (const [key, value] of Object.entries(lesson)) assert((await field(key).inputValue()).includes(value));
  assert((await field('source').inputValue()).includes('源自项目《' + projectName + '》· K001@r1'));
  assert.equal(await field('active').isChecked(), false);
  await field('body').fill(lesson.body + extra);
  const { sent, data } = await post('capture');
  assert.deepEqual([sent.library, sent.state, data.code], ['personal', 'draft', 'M002']);
  assert.equal((await read('history', data.id)).history.at(-1).body, lesson.body + extra);
  assert.equal((await read('history', k)).history.length, 1);
  console.log('PASS K001 → M001 → K002 一键待核、详情提炼另存 M002、抽屉转入与原卡保留');
}

async function projectChanges(ui) {
  const { page, loc, nav, panel, field, read, project, post } = ui;
  const snapshot = await read('state', '');
  const stateRoute = '**/api/core?read=state*';
  const reload = () => loc('[data-do=refresh]').click();
  // Replay role changes and an archive made in another tab without changing the test ledger.
  const collab = { ...snapshot.collab, enabled: true, memberId: 'former', members: [], online: false,
    conflicts: [], demands: [], takeovers: [], cardProposals: [], history: [] };
  const target = snapshot.cards.find((c) => c.code === 'K001');
  const spec = { ...target, id: 'spec-id', code: 'K003', kind: 'rule', title: '测试耐压边界',
    tags: ['规格基线'], shared: true };
  const stale = { ...spec, id: 'stale-id', code: 'K004', kind: 'note', title: '待复查耐压边界', stale: true, staleReasons: ['依据已换版'] };
  const manager = { ...collab, isHost: true, members: [{ memberId: 'former', domains: ['architecture'] }],
    cardProposals: [
      { id: 'fixture', state: 'pending', op: 'create', card: { ...lesson, kind: 'lesson', tags: [] } },
      { id: 'fixture-spec', state: 'pending', op: 'create', card: { kind: 'target', title: '输出电流', body: 'IOUT = 3 A', tags: [] } },
      { id: 'fixture-note', state: 'needs_detail', op: 'create', fromMemberId: 'former',
        card: { kind: 'note', title: '测试条件', body: '补充工作温度。', tags: ['文档导入'] } },
      { id: 'fixture-retire', state: 'pending', op: 'retire', card: {}, targetId: spec.id, baseRev: spec.rev },
      { id: 'fixture-revise', state: 'pending', op: 'revise', targetId: stale.id, baseRev: stale.rev,
        card: { kind: 'rule', title: stale.title, body: '复查后不得超过 6 V。', tags: ['规格基线'] } },
    ] };
  const cards = snapshot.cards.map((c) => c === target ? { ...c, shared: true } : c);
  cards.push(spec, stale);
  await page.route(stateRoute, (route) => route.fulfill({ json: { ...snapshot, cards, collab: manager } }));
  await reload();
  await loc('#libraryFilters [data-key=project]').click();
  const decide = loc('[data-do=teamProposalDecide][data-decision=approve]');
  await decide.waitFor();
  assert.equal(await decide.getAttribute('data-key'), 'fixture');
  assert.equal(await loc('[data-proposal=fixture-retire]').count(), 0);
  await nav('home');
  const focusSpec = loc('#inboxRows [data-do=teamProposalFocus][data-key=fixture-spec]');
  await loc('#captureForm').evaluate((form) => { form.dataset.ingesting = '1'; });
  await focusSpec.click();
  assert.match(await loc('#toast').textContent(), /正在解析文档/);
  await loc('#captureForm').evaluate((form) => { delete form.dataset.ingesting; });
  await focusSpec.click();
  assert(await loc('#specTiles').isVisible());
  assert(await loc('[data-proposal=fixture-spec]').evaluate((row) => row === document.activeElement));
  await loc('[data-proposal=fixture-retire]').filter({ hasText: '撤回' }).waitFor();
  await loc('[data-clamp-key="attention:card:stale-id"]').filter({ hasText: stale.title }).waitFor();
  await loc('[data-proposal=fixture-note] [data-do=teamProposalSupplement]').click();
  assert.deepEqual(await optionValues(field('kind')), ['rule', 'target', 'question', 'note']);
  assert.deepEqual(await optionValues(field('targetId')), ['', spec.id]);
  await field('tags').fill('');
  await field('note').fill('补充合成工况');
  await page.route(/\/api\/core\??$/, (route) => route.fulfill({ json: { ok: true } }), { times: 1 });
  const supplement = await post('supplementCardProposal');
  assert.deepEqual([supplement.sent.card.kind, supplement.sent.card.tags], ['note', ['规格基线']]);
  await loc('#toast').filter({ hasText: '提案已提交' }).waitFor();
  await loc('[data-proposal=fixture-spec] [data-decision=approve]').click();
  assert.equal(await field('targetId').locator('option').first().textContent(), '新建独立项目规格');
  assert.match(await field('kind').locator('..').innerText(), /条目类型/);
  assert.deepEqual(await optionValues(field('kind')), ['rule', 'target', 'question']);
  assert.deepEqual(await optionValues(field('targetId')), ['', spec.id]);
  await loc('#panel .actions [data-do=close]').click();
  // Only a revision of the stale shared card itself can select it. Keep the decision in the fixture.
  await page.route('**/api/core?read=history*', (route) => route.fulfill({ json: {
    history: [{ ...stale, body: '原耐压限值 6 V。' }],
  } }), { times: 1 });
  await loc('[data-proposal=fixture-revise] [data-decision=approve]').click();
  await loc('[data-target-preview]').filter({ hasText: '请核对原文' }).waitFor();
  assert.equal(await field('targetId').inputValue(), stale.id);
  assert.equal(await field('kind').locator('option[value=note]').textContent(), '规格备注');
  assert.deepEqual(await optionValues(field('targetId')), [spec.id, stale.id]);
  const customTags = Array.from({ length: 23 }, (_, i) => '耐压' + i);
  await field('tags').fill([...customTags, '超额标签'].join('，'));
  await loc('#confirmAction').click();
  await loc('#panelError').filter({ hasText: '最多填写 23 个自定义标签' }).waitFor();
  await field('tags').fill(['规格基线', customTags[0], ...customTags].join('，'));
  await page.route(/\/api\/core\??$/, (route) => route.fulfill({ json: { ok: true } }), { times: 1 });
  const { sent } = await post('decideCardProposal');
  assert.deepEqual([sent.mergeTargetId, sent.mergeTargetRev, sent.mergedCard.tags], [stale.id, stale.rev, ['规格基线', ...customTags]]);
  await loc('#toast').filter({ hasText: '已批准' }).waitFor();
  await nav('memory');
  await loc('#libraryFilters [data-key=personal]').click();
  await openMem(loc('#tiles [data-card]').first());
  await loc('#tiles [data-do=promoteCard]').first().click();
  await assertDraftConversion(ui);
  assert(await field('shared').isDisabled());
  await loc('#panel .actions [data-do=close]').click();
  await loc('#libraryFilters [data-key=project]').click();
  await decide.click();
  assert.deepEqual(await optionValues(field('kind')), knowledgeKinds);
  assert.deepEqual(await optionValues(field('targetId')), ['', target.id]);
  console.log('PASS 规格撤回提案分流、审批类型和目标隔离、原卡复查与基线标签保留');
  const retry = loc('#panel [data-retry-target]'), submit = loc('#confirmAction');
  await page.route('**/api/core?read=history*', (route) => route.fulfill({ status: 503, json: {} }), { times: 1 });
  await field('targetId').selectOption(target.id);
  await retry.waitFor();
  assert(await submit.isDisabled());
  await retry.click();
  await loc('[data-target-preview]').filter({ hasText: '请核对原文' }).waitFor();
  assert(await submit.isEnabled());
  page.once('dialog', (dialog) => dialog.accept());
  await loc('#panel .actions [data-do=close]').click();
  // Simulate a non-host architect whose edits are awaiting publication by the host.
  manager.isHost = false;
  await reload();
  await loc('[data-do=refresh]:not([data-busy])').waitFor();
  for (const action of ['revise', 'retire']) {
    await openMem(loc('#tiles [data-card="' + target.id + '"]'));
    await loc('#tiles [data-card="' + target.id + '"] [data-do=card]').first().click();
    await loc('#panel [data-do=' + (action === 'revise' ? 'edit' : 'retire') + ']').click();
    await field('reason').fill('模拟离线变更');
    await page.route(/\/api\/core\??$/, (route) => route.fulfill({ json: { ok: true, pending: true } }), { times: 1 });
    await post(action);
    await loc('#toast').filter({ hasText: '已提交变更，等待主机在线确认后同步生效。' }).waitFor();
    await nav('memory');
  }
  console.log('PASS 离线修订与撤回均提示等待主机确认');
  await page.unroute(stateRoute);
  console.log('PASS 模拟负责人转化禁用共享、审批目标正文读取失败时禁止提交，重试成功后解锁');
  await page.route(stateRoute, (route) => route.fulfill({ json: { ...snapshot, collab } }));
  await reload();
  await loc('#teamBadge').filter({ hasText: '本机只读' }).waitFor();
  await openMem(loc('#tiles [data-card]').first());
  await loc('#tiles [data-do=absorbCard]').first().waitFor();
  assert.equal(await loc('[data-do=promoteCard], [data-do=newCard]').count(), 0);
  await loc('#tiles [data-do=absorbCard]').first().click();
  assert(await field('library').and(loc('[value=personal]')).isChecked());
  await assertDraftConversion(ui);
  await loc('#panel .actions [data-do=close]').click();
  await nav('specs');
  assert.equal(await loc('[data-do=newSpecCard], [data-do=importDocCards]').count(), 0);
  assert.equal(await loc('#specsTopBand [data-do=simplifyGoal], #specsTopBand [data-do=goal]').count(), 0);
  await loc('#goalChip').click();
  await panel.locator('h2').filter({ hasText: '共同目标' }).waitFor();
  assert.equal(await panel.locator('#simplifyGoalBtn').count(), 0);
  await panel.locator('.actions [data-do=close]').click();
  await nav('review');
  assert.equal(await loc('[data-do=newSandbox], [data-do=newReview]').count(), 0);
  await page.unroute(stateRoute);
  const demand = { id: 'D" data-extra="demo', code: 'D001', state: 'open', comments: [], anchors: [],
    toDomain: 'layout', fromDomain: 'circuit', at: Date.now(), title: '合成需求', body: '核对间距' };
  const roster = { ...collab, isHost: false, members: [{ memberId: 'former', domains: ['layout'], name: '前成员' }],
    domains: { layout: '版图', circuit: '电路' }, ip: 'room', port: '<i>端口</i>', demands: [demand] };
  const seats = await page.evaluate((room) => {
    const team = CoreCollab({ state: () => ({ collab: room }) });
    return [room, { ...room, me: null }, { ...room, readOnly: true, me: {} }]
      .map((r) => [team.domains(r), team.pendingCount(r)]);
  }, roster);
  assert.deepEqual(seats, [[['layout'], 1], [[], 0], [[], 0]]);
  await page.route(stateRoute, (route) => route.fulfill({ json: { ...snapshot, collab: { ...roster, me: null } } }));
  await reload();
  await loc('#teamBadge').filter({ hasText: '团队项目 · 1 人' }).waitFor();
  await nav('team');
  await loc('.team-room').filter({ hasText: '本机已无团队席位' }).waitFor();
  assert.equal(await loc('[data-do=teamLeave], [data-do=teamPause], [data-extra]').count(), 0);
  assert.equal(await loc('.team-room .mono').textContent(), 'room:<i>端口</i>');
  for (const key of ['id', 'data-demand']) assert.equal(await loc('.team-demand').getAttribute(key), demand.id);
  const teamDemand = await loc('.team-demand').elementHandle();
  await waitForDeskPoll(page);
  assert(await teamDemand.evaluate((el) => el.isConnected), '协同信息未变时保留需求卡片');
  await nav('review');
  await page.unroute(stateRoute);
  await page.evaluate(() => localStorage.setItem('core.last-project', 'chosen-in-another-tab'));
  await reload();
  await loc('[data-do=newSandbox]').waitFor();
  assert.equal(await page.evaluate(() => localStorage.getItem('core.last-project')), 'chosen-in-another-tab');
  await page.evaluate((id) => localStorage.setItem('core.last-project', id), project);
  await nav('home');
  await loc('#captureText').fill('保留未提交输入');
  await page.route(stateRoute, (route) => {
    const selected = new URL(route.request().url()).searchParams.get('project');
    return selected === project
      ? route.fulfill({ status: 409, json: { error: '项目不存在，请刷新后重新选择。' } })
      : route.fulfill({ json: { ...snapshot, project: null, projects: [], cards: [], runs: [] } });
  });
  page.once('dialog', (dialog) => dialog.dismiss());
  await reload();
  await loc('#alert').filter({ hasText: '原项目已不可用' }).waitFor();
  assert.equal(await loc('#captureText').inputValue(), '保留未提交输入');
  page.once('dialog', (dialog) => dialog.accept());
  await reload();
  await loc('#firstProject').waitFor();
  assert.equal(await loc('#firstProject button').count(), 1);
  assert(!await page.evaluate(() => localStorage.getItem('core.last-project') || window.__awHasDraft()));
  console.log('PASS 模拟退队副本只读且允许吸收、跨标签页结项保留输入并回退空项目列表');
}

async function merge(ui) {
  const { loc, nav, panel, field, post, read } = ui;
  await nav('memory');
  const k = await seedCard(ui), m = await seedCard(ui, true);
  await loc('#libraryFilters [data-key=project]').click();
  await openMem(loc('#tiles [data-card="' + k + '"]'));
  await loc('#tiles [data-card="' + k + '"] [data-do=absorbCard]').click();
  await field('body').waitFor();
  assert(await field('library').and(loc('[value=personal]')).isChecked());
  assert(await field('library').and(loc('[value=project]')).isDisabled());
  await field('body').fill(lesson.body + extra);
  const snapshot = () => panel.evaluate((form) => [...new FormData(form)]);
  const before = await snapshot();
  async function applyMerge() {
    const { sent, data } = await post('analyzeKnowledge', loc('#auditCardBtn'));
    assert(!Object.hasOwn(sent, 'pmicModule'));
    assert.deepEqual([sent.library, data.source, data.verdict, data.combined.targetId],
      ['personal', 'template', 'merge', m]);
    await loc('[data-do=applyAuditMerge]').filter({ hasText: '采用融合方案并结合至 M001' }).click();
    assert(await field('reason').evaluate((node) => node.required));
    assert.equal(await panel.locator('[name=library]:enabled').count(), 0);
    assert(await field('active').isEnabled());
    assert(!await field('active').isChecked(), '采用融合方案后须由工程师重新核实');
  }
  await applyMerge();
  await field('active').check();
  for (const key of ['title', 'scope', 'source', 'kind', 'body']) {
    if (key === 'kind') await field(key).selectOption('note');
    else await field(key).fill('手动修改' + key);
    assert(!await field('active').isChecked(), key + ' 修改后须重新核实');
    await field('active').check();
  }
  await loc('#cardMerge #undoAuditMerge').filter({ hasText: '撤销融合方案' }).click();
  await assertDraftConversion(ui);
  assert(!await field('reason').evaluate((node) => node.required), '吸收时撤销融合应恢复可选理由');
  assert.deepEqual(await snapshot(), before);
  await applyMerge();
  await field('active').check();
  const revision = await post('revise');
  assert.deepEqual([revision.sent.id, revision.sent.rev, revision.sent.library, revision.data.library],
    [m, 1, 'personal', 'personal']);
  const { history } = await read('history', m);
  assert.deepEqual(history.map((c) => c.rev), [1, 2]);
  assert.equal(history[1].state, 'active');
  assert(history[1].body.includes(extra) && !history[0].body.includes(extra));
  assert.equal((await read('history', k)).history.length, 1);
  // A normal new card can be checked before merging, unlike a locked conversion.
  await loc('#tiles [data-card="' + m + '"]').filter({ hasText: 'R2' }).waitFor();
  await loc('[data-do=newPersonalCard]').click();
  await field('kind').selectOption('lesson');
  for (const [key, value] of Object.entries(lesson)) await field(key).fill(value);
  await field('active').check();
  const checked = await snapshot();
  await applyMerge();
  await loc('#undoAuditMerge').click();
  assert(!await field('reason').evaluate((node) => node.required));
  assert(await field('active').isChecked());
  assert.deepEqual(await snapshot(), checked);
  ui.page.once('dialog', (dialog) => dialog.accept());
  await loc('#panel .actions [data-do=close]').click();
  console.log('PASS 融合锁定归属、撤销恢复输入及核实勾选、重新融合至 M001 R2');
}

async function reviewDraftGuards({ page, loc, nav, review, panel }, approved) {
  const open = () => loc('.tile[data-review="' + approved.id + '"] [data-do=reviewOpen]')
    .filter({ hasText: '图纸与意见' }).click();
  const idea = '未提交的派工想法', note = '核对本版金属间距', draft = '/ic/unsaved';
  const leave = '确认放弃尚未保存的本机文件位置标注、审阅意见草稿并继续？';
  const cancelEdit = '放弃这次尚未提交的编辑？';
  const messages = [];
  let accept = '';
  const handle = (dialog) => {
    messages.push(dialog.message());
    return dialog.message() === accept ? dialog.accept() : dialog.dismiss();
  };
  const onlyPrompt = () => {
    assert.equal(messages.length, 1, JSON.stringify(messages));
    return messages.pop();
  };
  await review('close').click();
  await nav('flow');
  await loc('#roughIdea').fill(idea);
  await nav('review');
  page.on('dialog', handle);
  try {
    // A host can own the delivery and still have unsent suggestions on its verification page.
    const verified = await page.evaluate((material) => {
      const host = document.body.appendChild(document.createElement('section'));
      let called = false;
      const view = CoreReview.open(host, { ...material, geometry: null }, {
        continueWith() {}, verification: { code: 'D001', title: '合成回验', body: '核对间距' },
        verify() { called = true; },
      });
      host.querySelector('.cr-note').value = '尚未提交的建议';
      host.querySelector('[data-review=verify]').click();
      view.destroy();
      host.remove();
      return called;
    }, approved);
    assert(!verified);
    assert.equal(onlyPrompt(), '当前审阅页有未提交的意见草稿，确认离开并返回团队页？');

    await open();
    const opinion = loc('#reviewPage .cr-note'), path = loc('#reviewPage .cr-localSource [name=designPath]');
    const ruler = loc('#reviewPage [data-dv-action=measure]');
    await opinion.fill(note);
    await review('editLocalSource').click();
    await path.fill(draft);
    await review('forkSandbox').click();
    await panel.waitFor();
    await page.keyboard.press('Escape');
    await panel.waitFor({ state: 'hidden' });
    await ruler.click();
    await review('revise').click();
    await panel.locator('[data-do=addRow][data-key=changes]').click();
    await panel.locator('[data-row=changes] [data-do=delRow]').last().click();
    assert(await page.evaluate(() => document.activeElement === document.body));
    assert.deepEqual(messages, []);
    await page.keyboard.press('m');
    assert.equal(await ruler.getAttribute('aria-pressed'), 'true');
    accept = cancelEdit;
    await page.keyboard.press('Escape');
    await panel.waitFor({ state: 'hidden' });
    assert.equal(onlyPrompt(), cancelEdit);
    assert.equal(await ruler.getAttribute('aria-pressed'), 'true');
    accept = '';
    await review('close').click();
    assert.equal(onlyPrompt(), leave);
    await Promise.all([page.waitForEvent('dialog'), review('continue').click()]);
    await page.waitForFunction(() => document.querySelector('#reviewPage [data-review=continue]')?.disabled === false);
    const flow = onlyPrompt();
    assert.match(flow, /任务/);
    assert.match(flow, /本机/);
    assert(!await loc('#reviewPage .cr-status').isVisible());
    // The PMIC shell remains mounted and all navigation observes the same draft guard.
    assert(await loc('#shell').isVisible());
    for (const [selector, text] of [['#nav [data-key=home]', /意见/], ['[data-do=project]', /项目/],
      ['[data-do=shutdown]', /停止/]]) {
      await loc(selector).click();
      const prompt = onlyPrompt();
      assert.match(prompt, text);
      assert.match(prompt, /位置/);
    }
    assert.equal(await path.inputValue(), draft);
    assert.equal(await opinion.inputValue(), note);
    accept = leave;
    await review('close').click();
    assert.equal(onlyPrompt(), leave);
    await nav('flow');
    assert.equal(await loc('#roughIdea').inputValue(), idea);
    await loc('#roughIdea').fill('');
    assert(!await page.evaluate(() => window.__awHasDraft()));
    await nav('review');
    await open();
  } finally {
    page.off('dialog', handle);
  }
  console.log('PASS 审阅草稿合并确认、回验与派工取消保留输入、编辑弹窗隔离画布快捷键');
}

async function revisionEvidence({ page, nav, loc, review, panel, field, post, read }) {
  await nav('review');
  let sandboxBasis;
  const rows = panel.locator('[data-row=checks]');
  const checks = [['间距核查', '合成间距 0.8 µm'], ['过冲核查', '合成峰值 1.3 V']];
  const drawing = { name: source.geometryFile, mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(geometry)) };
  const wave = { name: source.waveFile, mimeType: 'text/csv', buffer: Buffer.from('time [us],VOUT [V]\n0,0\n1,1.3\n2,1.2\n') };
  for (const sandbox of [true, false]) {
    const action = sandbox ? 'saveSandbox' : 'stage', key = sandbox ? 'sketch' : 'proposal';
    const title = sandbox ? '沙盒证据' : '候选证据';
    const submit = async (version) => {
      await field('title').fill(title + version);
      if (!sandbox) await field('attested').check();
      const { sent, data } = await post(action);
      await loc('#breadcrumb').filter({ hasText: title + version }).waitFor();
      return { payload: sent[key], stored: await read('review', data.id) };
    };
    await loc(sandbox ? '[data-do=newSandbox]' : '[data-do=newReview]').click();
    await field('subject').fill(title);
    await field('summary').fill('核对附件换版与本机标注。');
    await field('geometryFile').setInputFiles(drawing);
    await page.waitForFunction(() => document.querySelector('#panelForm [name=designPath]').value);
    for (const [name, detail] of checks) {
      await panel.locator('[data-do=addRow][data-key=checks]').click();
      await rows.last().locator('[name=name]').fill(name);
      await rows.last().locator('[name=detail]').fill(detail);
      await rows.last().locator('[name=status]').selectOption('passed');
    }
    const first = await submit(1);
    await review('revise').click();
    await field('keepDrawings').check();
    const kept = await submit(2);
    assert(!Object.hasOwn(kept.payload, 'localSource'));
    assert.deepEqual(kept.stored.localSource, first.stored.localSource);
    assert.deepEqual(kept.stored.checks.map((c) => c.status), ['passed', 'passed']);
    await review('revise').click();
    await field('keepDrawings').check();
    await field('designPath').fill('/ic/rechecked');
    const manual = await submit(3);
    assert.deepEqual(manual.payload.expectedLocalSource, kept.stored.localSource);
    assert.deepEqual(manual.stored.localSource, { ...kept.stored.localSource, designPath: '/ic/rechecked' });
    await review('revise').click();
    await field('keepDrawings').check();
    assert.equal(await field('designPath').inputValue(), '/ic/rechecked');
    if (sandbox) await field('keepDrawings').uncheck();
    else await field('removeDrawings').check();
    for (const key of ['libCellView', 'designPath', 'wavePath', 'simCondition'])
      assert.equal(await field(key).inputValue(), '', title + ' 移除后残留 ' + key);
    assert.deepEqual(await rows.locator('select[name=status]').evaluateAll((els) => els.map((el) => el.value)),
      ['unverified', 'unverified']);
    if (!sandbox) {
      await field('keepDrawings').uncheck();
      await field('removeDrawings').uncheck();
    }
    for (const [name, file] of [['waveFile', wave], ['geometryFile', { ...drawing, name: 'replacement.json' }]]) {
      for (const row of await rows.all()) await row.locator('[name=status]').selectOption('passed');
      await field(name).setInputFiles(file);
      const values = await rows.evaluateAll((els) => els.map((row) =>
        ['name', 'detail', 'status'].map((key) => row.querySelector('[name=' + key + ']').value)));
      assert.deepEqual(values, checks.map((check) => [...check, 'unverified']), title + name);
    }
    const replaced = await submit(4);
    if (sandbox) sandboxBasis = replaced.stored;
    assert.deepEqual(replaced.payload.expectedLocalSource, manual.stored.localSource);
    assert.deepEqual(replaced.stored.checks.map((c) => c.status), ['unverified', 'unverified']);
    await review('close').click();
  }
  console.log('PASS 沙盒与候选换 CSV / JSON 重置全部核验，沿用附件保留标注，手改与替换提交标注快照');
  // The drawer sees the real sandbox listing, with synthetic job pins.
  const state = await read('state'), { id, rev, sha, subject } = sandboxBasis;
  const step = { id: 'W-001', worker: 'design', state: 'done', history: [], coreRefs: [] };
  state.runs = [{ id: 'R-001', task: '核对沙盒依据', flow: 'design', goalRev: 1, updated: Date.now(),
    done: 1, state: 'done', reasons: [], steps: [step] }];
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: state }));
  await nav('memory');
  const drawer = loc('#knowledgeDrawer'), node = drawer.locator('.ck-node[data-id="' + id + '"]');
  for (const [pin, stale] of [[[id, rev, sha, 'sandbox'].join('|'), false],
    [[id, rev - 1, sha, 'sandbox'].join('|'), true], [{ id, rev, sha: 'f'.repeat(64) }, true]]) {
    step.coreBasis = pin;
    await loc('[data-do=refresh]').click();
    await loc('[data-do=refresh]:not([data-busy])').waitFor();
    await loc('#content [data-do=knowledge]').click();
    await node.waitFor();
    assert((await node.getAttribute('aria-label')).includes(subject));
    assert.equal(await drawer.locator('.ck-focus.ck-affected').count(), Number(stale));
    await drawer.locator('.ck-close').click();
  }
  console.log('PASS 沙盒图纸依据按实际版次与指纹检查失效');
}

async function drawings(ui) {
  const { page, ctx, loc, nav, panel, field, post, read, review, project, offlineFile, offlineURL } = ui;
  const info = loc('#reviewPage .cr-rail .cr-localSource');
  const clearGeometry = panel.locator('[data-review=clearGeometryFile]');
  const clearWave = panel.locator('[data-review=clearWaveFile]');
  const confirmDiscard = async (trigger, discard = false) => {
    assert(await page.evaluate(() => window.__awHasDraft()));
    const [message] = await Promise.all([
      page.waitForEvent('dialog').then(async (dialog) => {
        if (discard) await dialog.accept();
        else await dialog.dismiss();
        return [dialog.type(), dialog.message()];
      }),
      trigger(),
    ]);
    assert.deepEqual(message, ['confirm', '放弃尚未保存的本机原始文件位置标注？']);
  };
  const upload = async () => {
    await field('verifyHint').fill(source.verifyHint);
    await field('geometryFile').setInputFiles({
      name: source.geometryFile, mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(geometry)),
    });
    await page.waitForFunction(() => document.querySelector('#panelForm [name=designPath]').value);
    for (const key of ['libCellView', 'designPath', 'wavePath', 'simCondition', 'verifyHint'])
      assert.equal(await field(key).inputValue(), source[key], key);
    await field('waveFile').setInputFiles({
      name: source.waveFile, mimeType: 'text/csv', buffer: Buffer.from('time [us],VOUT [V]\n0,0\n1,1.3\n2,1.2\n'),
    });
  };
  const checkFiles = (payload) => {
    assert.deepEqual(payload.localSource, source);
    assert(!('localSource' in payload.geometry || 'sourceMeta' in payload.geometry));
    assert.equal(payload.geometry.layout.shapes[0].net, 'IN');
    assert.match(payload.geometry.wave.digest, /^[a-f0-9]{64}$/);
  };
  const copy = async (where, value) => {
    await where.locator('dd').filter({ hasText: value }).locator('[data-review=copyPath]').click();
    assert.equal(await page.evaluate(() => window.copiedPath), value);
  };
  const download = async (link) => {
    const [file] = await Promise.all([page.waitForEvent('download'), link.click()]);
    assert.equal(await file.failure(), null);
    assert((await stat(await file.path())).size > 0);
    return file;
  };

  await nav('review');
  await loc('[data-do=newReview]').click();
  assert.equal(await panel.locator('.cr-tools a[download]').count(), files.length);
  for (const name of files) {
    const file = await download(panel.locator('.cr-tools a[download][href="/eda-tools/' + name + '"]'));
    assert.equal(file.suggestedFilename(), name);
  }
  console.log('PASS 5 个 EDA 工具链接均可下载非空文件');
  await field('subject').fill('功率管');
  await field('title').fill('合成版图 V1');
  await field('summary').fill('仅测试版图与波形对照，实际器件待验证。');
  await panel.locator('[data-do=addRow][data-key=changes]').click();
  const change = panel.locator('[data-row=changes]');
  for (const [key, value] of Object.entries({ name: 'm1', before: '10', after: '11', unit: 'µm', why: '留出过孔余量' }))
    await change.locator('[name=' + key + ']').fill(value);
  await upload();
  await field('attested').check();
  const first = await post('stage');
  checkFiles(first.sent.proposal);
  const id = first.data.id, candidate = await read('review', id);
  checkFiles(candidate);
  await info.waitFor();
  for (const colorScheme of ['dark', 'light']) {
    await page.emulateMedia({ colorScheme });
    await loc('html[data-theme=' + colorScheme + ']').waitFor();
    assert(await info.isVisible());
  }
  const details = await info.innerText();
  for (const value of [...Object.values(source), candidate.geometryHash.slice(0, 12), candidate.geometry.wave.digest.slice(0, 12)])
    assert(details.includes(value), '未显示 ' + value);
  await copy(info, source.designPath);
  await copy(loc('#reviewPage .cr-wave'), source.wavePath);
  await loc('.cr-note').fill('合成版图仅供界面核验。');
  await loc('.cr-consent').check();
  await loc('.cr-ack').check();
  await review('editLocalSource').click();
  await info.locator('[name=designPath]').fill('/ic/draft');
  await confirmDiscard(() => review('approve').click());
  assert.equal(await info.locator('[name=designPath]').inputValue(), '/ic/draft');
  await review('cancelLocalSource').click();
  const beforeDecision = (await read('state', '')).cards.map((c) => c.id).sort();
  await post('decide', review('approve'));
  await loc('.tile[data-review="' + id + '"] [data-do=reviewOpen]').filter({ hasText: '图纸与意见' }).click();
  const approved = await read('review', id);
  assert.deepEqual([approved.state, approved.major], ['approved', 1]);
  const afterDecision = (await read('state', '')).cards;
  assert.deepEqual(afterDecision.map((c) => c.id).sort(), beforeDecision, 'decide 不应写入知识卡');
  ui.approved = approved;
  const base = '/ic/rechecked/V1', current = '/ic/rechecked/V2';
  await review('editLocalSource').click();
  await info.locator('[name=designPath]').fill(base);
  await confirmDiscard(() => review('close').click());
  const { sent } = await post('updateLocalSource', review('saveLocalSource'));
  assert.deepEqual(sent, { action: 'updateLocalSource', projectId: project, id, rev: approved.rev,
    expectedLocalSource: source, localSource: { ...source, designPath: base }, requestId: sent.requestId });
  await info.filter({ hasText: base }).waitFor();
  const saved = await read('review', id);
  assert.equal(saved.sha, approved.sha);
  assert.deepEqual(saved.localSource, sent.localSource);
  const html = await download(review('download'));
  await html.saveAs(offlineFile);
  const offline = await ctx.newPage();
  await offline.goto(offlineURL);
  await offline.locator('.cr-localSource').filter({ hasText: base }).waitFor();
  assert.equal(await offline.locator('[data-review=editLocalSource]').count(), 0);
  await offline.close();
  console.log('PASS 导入剥离源信息、路径复制、批准 V1 后修改本地标注、摘要未变、离线只读');

  await reviewDraftGuards(ui, approved);
  await review('revise').click();
  await field('keepDrawings').check();
  assert.equal(await field('designPath').inputValue(), base);
  assert.equal(await field('wavePath').inputValue(), source.wavePath);
  await field('designPath').fill(current);
  await field('wavePath').fill('');
  for (const simCondition of ['TT 25°C', 'FF 85°C']) {
    const replacement = { ...geometry, localSource: { ...geometry.localSource, simCondition } };
    await field('geometryFile').setInputFiles({
      name: 'replacement.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(replacement)),
    });
    await page.waitForFunction((value) => document.querySelector('#panelForm [name=simCondition]').value === value,
      simCondition);
    assert.equal(await field('designPath').inputValue(), current);
    assert.equal(await field('wavePath').inputValue(), '');
  }
  await clearGeometry.click();
  assert.equal(await field('simCondition').inputValue(), source.simCondition);
  assert.equal(await field('wavePath').inputValue(), '');
  await field('title').fill('合成版图 V2');
  await change.locator('[name=after]').fill('12');
  await change.locator('[name=why]').fill('扩大余量');
  await field('attested').check();
  const second = await post('stage');
  const updated = { ...source, designPath: current };
  delete updated.wavePath;
  assert.deepEqual(second.sent.proposal.localSource, updated);
  assert.deepEqual((await read('review', second.data.id)).localSource, updated);
  await info.filter({ hasText: current }).waitFor();
  await loc('#reviewPage [aria-label^="查看对照"]').first().click();
  const inline = loc('#reviewPage .ci-inline');
  await inline.locator('.ci-full').filter({ hasText: '返回审阅详情' }).waitFor();
  assert(await loc('#shell').isVisible());
  assert.equal(await loc('#reviewPage dialog[open]').count(), 0);
  await inline.locator('.ci-full').click();
  await inline.waitFor({ state: 'detached' });
  await review('close').click();
  await nav('home');
  await loc('#newKnowledge [data-do=absorbCard]').first().waitFor();
  await loc('#changeSpot [data-do=inspect][data-key="' + second.data.id + '"]').first().click();
  const compare = loc('#inspector .cr-localCompare');
  await compare.waitFor();
  assert.equal(await loc('#knowledgeDrawer').getAttribute('aria-hidden'), 'true');
  const prior = compare.locator('.cr-localSource').filter({ hasText: '基线原始位置' });
  const latest = compare.locator('.cr-localSource').filter({ hasText: '本版原始位置' });
  await copy(prior, base);
  await copy(prior, source.wavePath);
  await copy(latest, current);
  assert(!(await latest.innerText()).includes(source.wavePath));
  assert(!await page.evaluate(() => window.__awHasDraft()));
  await latest.locator('[data-review=editLocalSource]').click();
  const unsaved = latest.locator('[name=designPath]');
  await unsaved.fill('/ic/unsaved');
  await confirmDiscard(() => page.keyboard.press('Escape'));
  assert.equal(await loc('#inspector').getAttribute('aria-hidden'), 'false');
  assert.equal(await unsaved.inputValue(), '/ic/unsaved');
  await confirmDiscard(() => loc('#inspector .ci-close').click(), true);
  await loc('#inspector[aria-hidden=true]').waitFor({ state: 'attached' });
  assert(!await page.evaluate(() => window.__awHasDraft()));
  assert.deepEqual((await read('review', second.data.id)).localSource, updated);
  console.log('PASS V2 仅清空波形路径、保留基线、拦截未保存标注的审批与关闭');
  await nav('review');
  await loc('[data-do=newSandbox]').click();
  await field('subject').fill('验证支路');
  await field('title').fill('本地沙盒');
  await field('summary').fill('使用合成示意稿，验证源文件定位。');
  await upload();
  const sandbox = await post('saveSandbox');
  checkFiles(sandbox.sent.sketch);
  await info.filter({ hasText: source.designPath }).waitFor();
  checkFiles(await read('review', sandbox.data.id));
  await review('close').click();
  await loc('[data-do=newSandbox]').click();
  await field('subject').fill('无附件推演');
  await field('title').fill('待补标');
  await field('summary').fill('先保存，再补充本机位置。');
  assert(!await clearGeometry.isVisible() && !await clearWave.isVisible());
  await field('geometryFile').setInputFiles({
    name: 'bad.json', mimeType: 'application/json', buffer: Buffer.from('{'),
  });
  const error = panel.locator('.cr-importStatus[data-tone=danger]');
  await error.filter({ hasText: '图纸 JSON 无法解析' }).waitFor();
  await clearGeometry.click();
  assert.equal(await field('geometryFile').inputValue(), '');
  assert(!await error.isVisible() && !await clearGeometry.isVisible());
  await field('waveFile').setInputFiles({
    name: 'wrong.csv', mimeType: 'text/csv', buffer: Buffer.from('wrong'),
  });
  await clearWave.click();
  assert.equal(await field('waveFile').inputValue(), '');
  assert(!await clearWave.isVisible());
  const blank = await post('saveSandbox');
  assert.deepEqual(blank.sent.sketch.localSource, {});
  await review('editLocalSource').click();
  await info.locator('[name=wavePath]').fill(source.wavePath);
  const marked = await post('updateLocalSource', review('saveLocalSource'));
  assert.deepEqual(marked.sent.expectedLocalSource, {});
  await info.filter({ hasText: source.wavePath }).waitFor();
  assert.equal((await read('review', blank.data.id)).localSource.wavePath, source.wavePath);
  assert.match(await page.title(), /PMIC辅助工作台 V1\.0/);
  console.log('PASS 主控台吸收入口、深浅色切换、沙盒导入、清除错选 JSON/CSV 后保存及补标');
}

async function workerConversions({ page, loc, nav, field, panel, post, read, review, approved }) {
  await review('close').click();
  await nav('review');
  await loc('.tile[data-review="' + approved.id + '"] [data-do=reviewOpen]').filter({ hasText: '图纸与意见' }).click();
  await review('extractCard').click();
  assert.equal(await field('kind').inputValue(), 'lesson');
  assert((await field('body').inputValue()).includes(approved.feedback.at(-1).note));
  assert((await field('body').inputValue()).includes(approved.summary));
  const ref = approved.id + ' / r' + approved.rev + ' / SHA-256 ' + approved.sha;
  assert.equal(await field('source').inputValue(), ref);
  const { sent: extraction, data: created } = await post('capture');
  assert.deepEqual([extraction.origin, extraction.kind, extraction.state, extraction.source],
    ['worker', 'lesson', 'draft', ref]);
  await panel.waitFor({ state: 'hidden' });
  await nav('memory');
  await loc('#libraryFilters [data-key=project]').click();
  const card = (await read('state', '')).cards.find((c) => c.id === created.id);
  assert.deepEqual([card.origin, card.state, card.library], ['worker', 'draft', 'project']);
  const tile = (id) => loc('#tiles [data-card="' + id + '"]');
  const head = async (id) => (await read('history', id)).history.at(-1);
  await openMem(tile(card.id));
  await tile(card.id).locator('[data-do=absorbCard]').click();
  assert((await field('scope').inputValue()).startsWith(recheckPrefix));
  const original = await post('convertKnowledgeCard');
  const personal = await head(original.data.id);
  assert.deepEqual([personal.origin, personal.state, personal.refs], ['worker', 'draft', []]);
  assert(personal.scope.startsWith(recheckPrefix));
  assert(personal.source.includes(card.code + '@r' + card.rev));
  await openMem(tile(personal.id));
  await tile(personal.id).locator('[data-do=promoteCard]').click();
  await panel.locator('.hint.attn').filter({ hasText: '重新核验' }).waitFor();
  await field('body').fill('合成回验补充，仍需逐项核对。');
  const [reply] = await Promise.all([
    page.waitForResponse((res) => new URL(res.url()).pathname === '/api/core' && res.request().method() === 'POST'),
    field('title').press('Enter'),
  ]);
  const sent = reply.request().postDataJSON(), result = await reply.json();
  assert.deepEqual([sent.action, sent.state, sent.origin, sent.body], ['capture', 'draft', 'worker', '合成回验补充，仍需逐项核对。']);
  assert(!sent.sourceKey && !sent.shared);
  assert.deepEqual(sent.refs, []);
  assert(reply.ok() && result.ok, result.error);
  const edited = await head(result.id);
  assert.deepEqual([edited.origin, edited.state, edited.body, edited.sourceKey], ['worker', 'draft', sent.body, '']);
  assert(!edited.shared);
  console.log('PASS 显式提炼审阅经验卡保留 worker 来源，未编辑转化与编辑稿回读均为待核且未共享');
}

async function lifecycleWidths({ page, loc }, area) {
  const surfaces = 'html, body, #shell, #workspaceBody, #content, .pmic-lifecycle-strip, .pmic-flow-workspace, ' +
    '.pmic-cockpit-grid, #cockpitLeft, #liveRunPanel, #runNow, #moduleCoverageMap, .module-coverage-grid, .module-pill, ' +
    '#runMilestones, .milestone-card, #agentBoard, #inbox, .inbox-card, #nextStepRelays, .relay-card, #outputs, ' +
    '.flow-rail, #flowMainCanvas, #flowForm, #flowReader, #reviewPage, #libraryFilters, #archiveDetail, .archive-architecture, ' +
    '#memDeckPanel, #memCatFilters, #tiles, .spec-toolbar, .spec-deck-cols, .spec-index-card, .spec-index-head, ' +
    '#memBatchBar, #specBatchBar, .batch-audit-detail, .batch-controls, ' +
    '.spec-index-body, .archive-group, .archive-overview, .pmic-maint-drawer, #validationCache, ' +
    '#panel[open], #panel[open] :is(.inside, #skillList, #localSkills, .skill-roles, .skill-item)';
  const decks = loc('#content .spec-deck-cols');
  const hasDeck = (await decks.count()) > 0;
  const cockpit = loc('.pmic-cockpit-grid'), hasCockpit = await cockpit.isVisible();
  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({ colorScheme });
    await loc('html[data-theme=' + colorScheme + ']').waitFor();
    for (const width of [320, 375, 768, 880, 881, ...(hasDeck ? [920, 921] : []),
      ...(hasCockpit ? [959, 960, 961, 1024] : [960]), 1280, 1540, 1920]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(() => new Promise(requestAnimationFrame));
      const overflow = await loc(surfaces).evaluateAll((nodes) => nodes
        .filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth)
        .map((el) => [el.id || el.className || el.tagName, el.scrollWidth, el.clientWidth]));
      assert.deepEqual(overflow, [], area + ' ' + colorScheme + ' ' + width + 'px 横向溢出');
      if (hasCockpit) assert(await cockpit.evaluate((grid) => {
        const left = grid.querySelector('#cockpitLeft').getBoundingClientRect();
        const right = grid.querySelector('#agentBoard').getBoundingClientRect();
        return left.width > 0 && right.width > 0 && (window.innerWidth > 960
          ? left.right <= right.left + 2 && Math.abs(left.top - right.top) <= 2
          : left.bottom <= right.top + 2 && Math.abs(left.left - right.left) <= 2);
      }), area + ' ' + colorScheme + ' ' + width + 'px 主控台双栏或堆叠位置错误');
      if (hasDeck) assert(await decks.evaluateAll((nodes, width) => nodes.every((deck) => {
        const cards = [...deck.querySelectorAll('.spec-index-card')];
        return new Set(cards.map((card) => card.getBoundingClientRect().left)).size ===
          (width > 920 && cards.length > 1 ? 2 : 1);
      }), width), area + ' ' + width + 'px 卡片列数错误');
    }
  }
  await page.setViewportSize({ width: 1540, height: 975 });
}

async function skillFixture({ page, read, panel, post, field, loc }) {
  // Probe only the isolated fixture. Never hide a failure of an installed skills backend.
  const [res] = await Promise.all([
    page.waitForResponse('**/api/core?read=localSkills*'),
    panel.locator('[data-do=scanSkills]').click(),
  ]);
  const status = res.status(), data = await res.json();
  if (status === 200) {
    assert(data.ok && data.items.some((s) => s.name === 'sample-local'));
    const sample = panel.locator('#localSkills .skill-item').filter({ hasText: 'sample-local' });
    const connected = await post('importLocalSkill', sample.getByRole('button', { name: '接入技能库' }));
    const local = connected.data.skill;
    assert.equal(connected.sent.key, data.items.find((s) => s.name === local.name).key);
    await panel.locator('[data-edit-skill="' + local.id + '"]').click();
    assert.equal(await field('body').inputValue(), '核对电压范围。');
    await lifecycleWidths({ page, loc }, '技能编辑');
    // Lose the first request before delivery, then lose the edited request's acknowledgement
    // after a real write. Only an unchanged retry may reuse the committed request ID.
    await page.evaluate(() => {
      const original = window.fetch;
      window.skillAttempts = [];
      window.fetch = async (url, opts) => {
        const payload = opts?.method === 'POST' && JSON.parse(opts.body);
        if (payload?.action !== 'saveSkill') return original(url, opts);
        window.skillAttempts.push(payload);
        if (window.skillAttempts.length === 1) throw Error('合成技能请求超时');
        window.fetch = original;
        const response = await original(url, opts);
        if (!response.ok) return response;
        await response.json();
        throw Error('合成技能回执超时');
      };
    });
    await loc('#confirmAction').click();
    await loc('#panelError').filter({ hasText: '合成技能请求超时' }).waitFor();
    await field('body').fill('核对负载范围。');
    await field('enabled').uncheck();
    await panel.locator('[name=roles][value=design]').check();
    await loc('#confirmAction').click();
    await loc('#panelError').filter({ hasText: '合成技能回执超时' }).waitFor();
    const [initial, committed] = await page.evaluate(() => window.skillAttempts);
    assert(initial.requestId && initial.requestId !== committed.requestId);
    const edited = await post('saveSkill');
    assert.deepEqual(edited.sent, committed);
    assert.deepEqual([edited.sent.expectedRev, edited.data.skill.rev], [local.rev, local.rev + 1]);
    assert.deepEqual([edited.sent.id, edited.data.skill.roles, edited.data.skill.enabled], [local.id, ['design'], false]);
    await panel.locator('[data-do=newSkill]').click();
    await field('name').fill('manual-check');
    await field('description').fill('人工编写的隔离示例');
    await field('body').fill('复核电压。');
    const created = await post('saveSkill');
    assert(!Object.hasOwn(created.sent, 'expectedRev'));
    assert.deepEqual(created.data.skill.roles, []);
    for (const { id, rev } of [edited.data.skill, created.data.skill]) {
      page.once('dialog', (dialog) => dialog.accept());
      const button = panel.locator('[data-delete-skill="' + id + '"]');
      const deleted = await post('deleteSkill', button);
      assert.deepEqual([deleted.data.id, deleted.sent.expectedRev], [id, rev]);
      await button.waitFor({ state: 'hidden' });
    }
    assert.deepEqual((await read('state')).skills, []);
    return { label: '真实技能接口' };
  }
  assert.deepEqual([status, data.error], [400, '此读取操作不受支持。']);
  assert(!Object.hasOwn(await read('state'), 'skills'), '技能库已合并，扫描接口必须可用');
  // Standalone UI worktree: preserve the native browser POST and record the UI policy
  // before omitting the two fields that this fixture cannot yet process.
  const requested = {};
  let skill;
  await page.route('**/api/core*', async (route) => {
    const req = route.request(), query = new URL(req.url()).searchParams.get('read');
    const cmd = req.postDataJSON();
    if (cmd?.action === 'importSkill' || cmd?.action === 'toggleSkill') {
      skill = { id: 'sample-load-step', name: 'load-step', description: '核对负载阶跃', roles: [],
        refFiles: [], chars: 8, enabled: cmd.enabled ?? true, rev: (skill?.rev || 0) + 1, origin: 'upload' };
      return route.fulfill({ json: { ok: true, skill } });
    }
    const plan = ['preview', 'dispatch'].includes(cmd?.action);
    if (!skill || (!plan && !['state', 'run'].includes(query))) return route.fallback();
    if (plan) {
      requested[cmd.action] = cmd.spec;
      const { preloadSkills, excludeSkills, ...spec } = cmd.spec;
      return route.continue({ postData: JSON.stringify({ ...cmd, spec }) });
    }
    const response = await route.fetch();
    if (response.status() !== 200) return route.fulfill({ response });
    const json = await response.json();
    if (query === 'state') json.skills = [skill];
    else if (query === 'run') {
      const work = json.steps[0];
      work.agentSteps = [{ step: 1, action: 'use_skill', skill: skill.name, chars: 8 }, ...(work.agentSteps || [])];
    }
    return route.fulfill({ response, json });
  });
  return { label: '隔离工作树未合并技能后端，模拟技能字段，跳过预览徽标', requested };
}

async function loadSkill(ui) {
  const { page, loc, nav, post, read, panel } = ui;
  await loc('#routing').click();
  await panel.locator('[data-open-skills]').filter({ hasText: '全局模型技能库（0）' }).waitFor();
  await page.keyboard.press('Escape');
  await loc('#content [data-open-skills]').filter({ hasText: '模型技能库' }).click();
  const backend = await skillFixture(ui);
  const buffer = Buffer.from('---\nname: load-step\ndescription: 核对负载阶跃\n---\n标明负载阶跃范围。');
  const imported = await post('importSkill', () => loc('#skillImport').setInputFiles({
    name: 'SKILL.md', mimeType: 'text/markdown', buffer,
  }));
  assert.deepEqual([imported.sent.fileName, imported.sent.contentBase64], ['SKILL.md', buffer.toString('base64')]);
  const { id, name, enabled } = imported.data.skill;
  assert(id && name === 'load-step');
  let rev = imported.data.skill.rev;
  const toggle = loc('#skillList [data-toggle-skill="' + id + '"]');
  for (const next of (enabled ? [false, true] : [true, false, true])) {
    const result = await post('toggleSkill', toggle.filter({ hasText: next ? '启用' : '停用' }));
    assert.equal(result.sent.expectedRev, rev);
    rev = result.data.skill.rev;
    assert.deepEqual([result.sent.id, result.sent.enabled, result.data.skill.enabled], [id, next, next]);
  }
  await toggle.filter({ hasText: '停用' }).waitFor();
  await lifecycleWidths(ui, '全局模型技能库');
  await page.keyboard.press('Escape');
  await panel.waitFor({ state: 'hidden' });
  assert((await read('state')).skills.some((s) => s.id === id && s.enabled));
  await nav('flow');
  const form = loc('#flowForm'), select = form.locator('[data-skill-policy="' + id + '"]');
  const summary = form.locator('summary').filter({ hasText: '全局模型技能 · AI 员工可调用' });
  if (!await select.isVisible()) await summary.click();
  assert.deepEqual(await optionValues(select), ['auto', 'preload', 'exclude']);
  assert.equal(await select.inputValue(), 'auto');
  await select.selectOption('preload');
  await form.locator('[name=flow][value=distill]').check();
  assert(await summary.isHidden());
  await nav('memory');
  await nav('flow');
  assert(await loc('.flow-rail [data-open-skills]').isVisible());
  await form.locator('[name=flow][value=design]').check();
  assert.equal(await select.inputValue(), 'preload', '往返知识库须保留技能策略');
  return { id, name, backend, select, summary };
}

async function lifecycleAnalysis(ui) {
  const { page, loc, nav, field, panel, post, read, project, review } = ui;
  await nav('specs');
  await loc('[data-do=newSpecCard]').click();
  await field('kind').selectOption('rule');
  await field('body').fill('核验负载与电源电压范围。');
  await field('active').check();
  await post('capture');
  await nav('memory');
  const k = await seedCard(ui, false, 'K002'), m = await seedCard(ui, true);
  const skill = await loadSkill(ui);
  const form = loc('#flowMainCanvas #flowForm'), reader = loc('#flowMainCanvas #flowReader');
  const policy = (key) => form.locator('[data-policy="' + key + '"]');
  assert.deepEqual(await form.locator('[name=deliveryTarget]').evaluateAll((nodes) => nodes.map((n) => n.value)),
    ['architecture', 'cards', 'analysis']);
  assert.equal(await form.locator('[data-do=archiveProject], [data-do=goal]').count(), 0);
  for (const [name, id] of [['本项目现行规格与硬边界标尺'], ['本项目模块设计经验', k], ['本人跨项目知识库', m]]) {
    const summary = form.locator('summary').filter({ hasText: name });
    await summary.click();
    if (id) await policy(id).selectOption('include');
    else assert.match(await summary.locator('..').innerText(), /常驻必带/);
  }
  await form.locator('[name=flow][value=technical]').check();
  await form.locator('[name=task]').fill('比较负载阶跃恢复时间及工作条件');
  await form.locator('[name=accept]').fill('列出适用范围与待复核项');
  await form.locator('[name=deliveryTarget][value=cards]').check();
  assert.match(await loc('#graphPreview').innerText(), /知识整理/);
  await form.locator('[name=deliveryTarget][value=analysis]').check();
  assert.doesNotMatch(await loc('#graphPreview').innerText(), /知识整理/);
  assert.match(await loc('#sequenceInfo').innerText(), /2 岗 · 省去自动建卡汇总/);
  if (!await skill.select.isVisible()) await skill.summary.click();
  await skill.select.selectOption('exclude');
  const excluded = await post('preview', loc('#preview'));
  const excludedSpec = skill.backend.requested?.preview || excluded.sent.spec;
  assert.deepEqual(excludedSpec.excludeSkills, [skill.id]);
  assert(!excludedSpec.preloadSkills && excluded.data.steps.every((s) => !s.availableSkills?.includes(skill.name)));
  await panel.locator('.actions [data-do=close]').click();
  await skill.select.selectOption('preload');
  await lifecycleWidths(ui, '作业编排');
  const before = await read('state', '');
  const preview = await post('preview', loc('#preview'));
  assert.equal(preview.sent.spec.deliveryTarget, 'analysis');
  const selectedSpec = skill.backend.requested?.preview || preview.sent.spec;
  assert.deepEqual(selectedSpec.preloadSkills, [skill.id]);
  assert(!selectedSpec.excludeSkills);
  if (!skill.backend.requested) for (const s of preview.data.steps) {
    assert(s.preloadedSkills.includes(skill.name));
    await panel.locator('[data-preview-worker="' + s.worker + '"] .skill-badges')
      .filter({ hasText: '已预载 · ' + skill.name }).waitFor({ state: 'attached' });
  }
  assert.deepEqual(preview.data.steps.map((s) => s.worker), ['feasibility', 'tech_challenge']);
  const labels = ['规格硬边界', '项目模块经验', '本人跨项目知识'];
  for (const label of labels) assert((await panel.textContent()).includes(label), '缺少来源 ' + label);
  assert.deepEqual(preview.data.steps[0].selected.map((c) => c.sourceLabel).sort(), labels.sort());
  assert.match(await panel.innerText(), /专项分析.*不自动建卡/);
  await field('allow').check();
  const { data: job, sent } = await post('dispatch');
  assert.equal(sent.spec.deliveryTarget, 'analysis');
  assert.deepEqual((skill.backend.requested?.dispatch || sent.spec).preloadSkills, [skill.id]);
  assert.equal(job.ids.length, 2);
  await reader.locator('[data-step="' + job.ids[1] + '"] [data-do=distillJobCards]').waitFor({ timeout: 16000 });
  assert.equal(await panel.count(), 0);
  assert.equal(await reader.getAttribute('data-runid'), job.id);
  assert.equal(await reader.locator('[data-do=distillJobCards]').count(), 2);
  assert.equal(await reader.locator('[data-do=jobSandbox]').count(), 2);
  assert.equal(await reader.locator('[data-do=jobReview]').count(), 2);
  assert.match(await loc('.flow-rail').innerText(), /专项分析/);
  const delivered = await read('state', '');
  assert.deepEqual(delivered.cards.map((c) => c.id).sort(), before.cards.map((c) => c.id).sort());
  assert.deepEqual(delivered.architectures, before.architectures);
  assert.deepEqual(delivered.runs[0].steps.map((s) => s.worker), ['feasibility', 'tech_challenge']);
  await lifecycleWidths(ui, '作业阅读');
  const step = reader.locator('[data-step="' + job.ids[0] + '"]');
  if (!await step.evaluate((el) => el.open)) await step.locator(':scope > summary').click();
  const deliveredStep = (await read('run', job.id)).steps[0];
  const trace = deliveredStep.agentSteps.find((v) => v.action === 'use_skill');
  assert(trace?.skill === skill.name && trace.chars > 0);
  await step.locator('.agent-trail li').filter({ hasText: '调用全局技能 · ' + skill.name + ' · ' + trace.chars + ' 字' }).waitFor();
  console.log('PASS 原生技能导入、启停、往返保留预载、排除与调用轨迹（' + skill.backend.label + '）');
  await step.locator('[data-do=distillJobCards]').click();
  await loc('#panel.is-docked[open]').waitFor();
  const excerpt = '请分别记录负载阶跃条件、稳态电压与恢复判据，核对原始波形后再形成结论。';
  await field('text').fill(excerpt);
  const [request, result] = await Promise.all([
    page.waitForRequest((r) => r.method() === 'POST' && r.postDataJSON()?.action === 'distillArchitectureCards')
      .then((r) => r.postDataJSON()), post('distillArchitectureCards'),
  ]);
  assert.deepEqual([request.projectId, request.jobId, request.text], [project, job.ids[0], excerpt]);
  assert(result.data.count > 0);
  await panel.waitFor({ state: 'hidden' });
  const after = (await read('state', '')).cards.filter((c) => !before.cards.some((v) => v.id === c.id));
  assert.equal(after.length, result.data.count);
  assert(after.every((c) => c.state === 'draft' && !c.shared));
  await nav('flow');
  await reader.locator('[data-step="' + job.ids[0] + '"]').waitFor();
  // Use the real step receipt for both handoffs and the actual frozen references for the revision banner.
  if (!await step.evaluate((el) => el.open)) await step.locator(':scope > summary').click();
  for (const key of ['jobReview', 'jobSandbox']) {
    await step.locator('[data-do=' + key + ']').click();
    await loc('#panel.is-docked[open] .run-companion').waitFor();
    assert.equal(await field('summary').inputValue(), await step.locator(':scope > pre.word').textContent());
    if (key === 'jobReview') await panel.locator('.actions [data-do=close]').click();
  }
  await field('subject').fill('负载阶跃验证');
  const { data: sandbox } = await post('saveSandbox');
  const origin = ({ sourceJob, sourceRev, sourceHash }) => [sourceJob, sourceRev, sourceHash];
  const receipt = await read('review', sandbox.id);
  assert.deepEqual(origin(receipt), [job.ids[0], 1, deliveredStep.resultHash]);
  await review('promoteProposal').click();
  await field('attested').check();
  const candidate = await post('stage');
  assert.deepEqual(origin(candidate.sent.proposal), origin(receipt));
  assert.deepEqual(origin(await read('review', candidate.data.id)), origin(receipt));
  await review('extractCard').waitFor();
  await nav('flow');
  await post('publishRunArchitecture', reader.locator('[data-do=publishRunArch]'));
  await loc('#archPage').waitFor();
  const baseline = (await read('architecture')).architecture;
  const frozen = before.cards.find((c) => c.code === 'K001');
  assert(baseline.refs.some((ref) => ref.id === frozen.id && ref.rev === 1));
  assert.deepEqual(baseline.updatedSpecs, []);
  await nav('specs');
  const tile = loc('#specTiles [data-card="' + frozen.id + '"]');
  await openSpec(tile);
  await tile.locator('[data-do=edit]').click();
  await field('body').fill('核验负载与电源电压范围，补充输入电压上限。');
  await field('reason').fill('补充边界条件');
  await field('active').check();
  await post('revise');
  const revised = (await read('architecture')).architecture;
  assert.deepEqual(revised.updatedSpecs.map((s) => [s.id, s.pinnedRev, s.currentRev]), [[frozen.id, 1, 2]]);
  assert.equal(revised.markdown, baseline.markdown);
  await nav('arch');
  await loc('.arch-spec-update').filter({ hasText: 'K001 R1→R2' }).waitFor();
  await loc('[data-do=refreshArchFromSpecs]').click();
  assert.equal(await policy(frozen.id).inputValue(), 'include');
  assert.equal(await form.locator('[name=deliveryTarget]:checked').inputValue(), 'architecture');
  console.log('PASS AI 作业经沙盒起草候选保留工作号、版次及指纹，专项分析手动存架构、冻结规格真实升版及局部刷新');
  console.log('PASS 三态产出归宿、三组依据、专项分析两岗零自动卡、单步提炼待核、作业阅读（隔离合成执行器）');
}

async function lifecycleReview(ui) {
  const { page, loc, nav, panel, field, review, read, post } = ui;
  const keys = () => loc('#nav [data-key]').evaluateAll((nodes) => nodes.map((n) => n.dataset.key));
  assert.deepEqual(await keys(), lifecycleKeys);
  assert.deepEqual(await loc('#nav [data-key]').evaluateAll((nodes) =>
    nodes.map((n) => [...n.childNodes].filter((el) => el.nodeType === Node.TEXT_NODE).map((el) => el.data).join('').trim())),
    ['主控台', '目标与规格', '项目架构', '图纸与验证', 'AI 作业', '知识库']);
  for (const target of ['#knowledgeFunnel', '.bottom-tools [data-key=runs]', '.side-section:has(#runCount)']) {
    assert.equal(await loc(target).count(), 1);
    assert(await loc(target).isHidden());
  }
  const strip = loc('.pmic-lifecycle-strip [data-do=nav]');
  assert.deepEqual(await strip.allTextContents(), ['目标 R1', '项目架构 待规划', '现行规格 0 条', '图纸基线 0 份', 'AI 作业 0 轮', '模块经验 0 条']);
  assert.equal(await loc('#outputsTitle').innerText(), '最近工程变更');
  await lifecycleWidths(ui, '主控台');
  await loc('#teamBadge').filter({ hasText: '个人项目 · 邀请同事' }).click();
  await loc('.team-start').waitFor();
  await nav('home');
  await strip.nth(3).click();
  const drawer = loc('#content > .stack > details.pmic-maint-drawer');
  const cache = drawer.locator('#validationCache');
  await drawer.waitFor();
  assert.equal(await loc('#content > .grid').count(), 0);
  assert.equal(await loc('#content h2').filter({ hasText: '一次工程交付' }).count(), 0);
  const panels = loc('#content > .stack > section.panel');
  assert.deepEqual(await panels.locator('.panel-head h2').allTextContents(), [
    '修订与待审阅', '本机独立验证与跨模块微调（仅本机可见 · 暂不同步项目主线）', '已接收的关键版本',
  ]);
  const width = (await loc('#content > .page-heading').boundingBox()).width;
  assert(await panels.evaluateAll((els, width) => els.every((el) => el.getBoundingClientRect().width === width), width));
  assert.equal(await cache.count(), 1);
  assert(await cache.isHidden());
  const summary = drawer.locator(':scope > summary');
  assert.match(await summary.innerText(), /验证缓存与本机隔离副本维护.*已释放/s);
  await summary.click();
  await cache.locator('[data-do=cleanupOrphans]').waitFor();
  await lifecycleWidths(ui, '图纸与验证及缓存维护');
  await summary.click();
  assert(await cache.isHidden());
  await loc('[data-do=newSandbox]').click();
  const seed = { domain: 'layout', subject: '设计边界核验', title: '合成沙盒', summary: '核对版图与引脚间距。' };
  await field('domain').selectOption(seed.domain);
  for (const key of ['subject', 'title', 'summary']) await field(key).fill(seed[key]);
  await field('geometryFile').setInputFiles({
    name: source.geometryFile, mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(geometry)),
  });
  await page.waitForFunction(() => document.querySelector('#panelForm [name=designPath]').value);
  for (const [group, row] of Object.entries({
    changes: { name: 'm1', before: '10', after: '11', unit: 'µm', why: '过孔余量' },
    checks: { name: '间距复核', detail: '合成条件，待复核' },
  })) {
    await panel.locator('[data-do=addRow][data-key=' + group + ']').click();
    for (const [key, value] of Object.entries(row)) await panel.locator('[data-row=' + group + '] [name=' + key + ']').fill(value);
  }
  const { data: sandbox } = await post('saveSandbox');
  await loc('#workspaceBody #content + #reviewPage').waitFor();
  assert(await loc('#shell').isVisible() && await loc('#content').isHidden());
  assert.match(await loc('#breadcrumb').textContent(), /图纸与验证.*合成沙盒/);
  await review('wide').click();
  assert(await loc('.core-side').isHidden());
  await review('wide').click();
  assert(await loc('.core-side').isVisible());
  await lifecycleWidths(ui, '沙盒审阅');
  await review('promoteProposal').click();
  for (const [key, value] of Object.entries(seed)) assert.equal(await field(key).inputValue(), value);
  assert.equal(await field('designPath').inputValue(), '');
  assert.equal(await field('wavePath').inputValue(), '');
  assert.equal(await panel.locator('[data-row=checks] [name=detail]').inputValue(), '合成条件，待复核');
  assert.equal(await panel.locator('[data-row=changes] [name=why]').inputValue(), '过孔余量');
  assert(!await field('adoptSketchGeometry').isChecked());
  await panel.locator('.actions [data-do=close]').click();
  await nav('review');
  assert(await loc('#content').isVisible() && await loc('#reviewPage').isHidden());
  const tile = loc('.sandbox-tile[data-sandbox="' + sandbox.id + '"]');
  await tile.locator('[data-do=sandboxToProposal]').filter({ hasText: '以此沙盒稿起草工程候选版' }).click();
  await field('adoptSketchGeometry').check();
  assert.equal(await field('designPath').inputValue(), source.designPath);
  await field('attested').check();
  const staged = await post('stage');
  assert.equal(staged.sent.proposal.geometry.layout.shapes[0].net, 'IN');
  assert.equal(staged.sent.proposal.localSource.designPath, source.designPath);
  assert(!('localSource' in staged.sent.proposal.geometry || 'sourceMeta' in staged.sent.proposal.geometry));
  const material = await read('review', staged.data.id);
  await review('extractCard').waitFor();
  const opinion = '需复核模拟地回流路径。';
  await loc('#reviewPage .cr-note').fill(opinion);
  await review('extractCard').click();
  assert((await field('body').inputValue()).includes(opinion));
  for (const discard of [false, true]) {
    if (discard) {
      const chip = panel.locator('[data-reason-chip]').first();
      await chip.click();
      await chip.click();
      assert.equal(await field('reason').inputValue(), '');
    }
    const [message] = await Promise.all([
      page.waitForEvent('dialog').then(async (d) => {
        if (discard) await d.accept();
        else await d.dismiss();
        return d.message();
      }),
      page.keyboard.press('Escape'),
    ]);
    assert.equal(message, '放弃这次尚未提交的编辑？');
    if (!discard) assert((await field('body').inputValue()).includes(opinion));
  }
  await panel.waitFor({ state: 'hidden' });
  await nav('review');
  await loc('.tile[data-review="' + material.id + '"] [data-do=reviewOpen]').filter({ hasText: '进入审阅' }).click();
  await loc('#reviewPage .cr-note').fill(opinion);
  await review('reviseArch').click();
  assert.equal(await loc('#flowForm [name=deliveryTarget]:checked').inputValue(), 'architecture');
  assert.equal(await loc('#flowForm [name=basis]').inputValue(), [material.id, material.rev, material.sha, material.state].join('|'));
  assert((await loc('#flowForm [name=task]').inputValue()).includes(opinion));
  await nav('review');
  await loc('.tile[data-review="' + material.id + '"] [data-do=reviewOpen]').filter({ hasText: '进入审阅' }).click();
  await loc('#reviewPage .cr-note').fill('仅优化负载瞬态');
  page.once('dialog', (d) => /任务草稿/.test(d.message()) ? d.accept() : d.dismiss());
  await review('continue').click();
  assert.equal(await loc('#flowForm [name=deliveryTarget]:checked').inputValue(), 'cards');
  assert.deepEqual(await loc('#flowForm [name=workers]:checked').evaluateAll((rows) => rows.map((r) => r.value)), ['design']);
  await nav('review');
  await tile.waitFor();
  // Verify personal-project V1 baseline (domain="") -> forkSandbox -> sandboxToProposal -> V2 candidate.
  await loc('[data-do=newReview]').click();
  await field('subject').fill('个人无域偏置基线');
  await field('title').fill('偏置基线 V1');
  await field('summary').fill('个人项目首版无职责域基线。');
  await field('geometryFile').setInputFiles({
    name: source.geometryFile, mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(geometry)),
  });
  await page.waitForFunction(() => document.querySelector('#panelForm [name=designPath]').value);
  await field('attested').check();
  const baseStage = await post('stage');
  await loc('#reviewPage .cr-note').fill('首版基线接收');
  await loc('#reviewPage .cr-consent').check();
  await loc('#reviewPage .cr-ack').check();
  await post('decide', review('approve'));
  await loc('.tile[data-review="' + baseStage.data.id + '"] [data-do=forkSandbox]').click();
  await field('designPath').fill('/ic/sandbox/cds');
  await panel.locator('[data-do=addRow][data-key=checks]').click();
  const check = (key) => panel.locator('[data-row=checks] [name=' + key + ']');
  await check('name').fill('间距');
  await check('detail').fill('合成检查结果');
  await check('status').selectOption('passed');
  const { data: forkedSandbox } = await post('saveSandbox');
  assert.equal(forkedSandbox.domain, 'circuit');
  await review('promoteProposal').click();
  assert.equal(await field('domain').inputValue(), 'circuit');
  await field('verifyHint').fill('手动标注不得被覆盖');
  await field('adoptSketchGeometry').check();
  assert.equal(await check('status').inputValue(), 'passed');
  await field('keepDrawings').check();
  assert.equal(await field('designPath').inputValue(), source.designPath);
  assert.equal(await check('status').inputValue(), 'unverified');
  await field('adoptSketchGeometry').check();
  assert.equal(await field('designPath').inputValue(), '/ic/sandbox/cds');
  assert.equal(await field('verifyHint').inputValue(), '手动标注不得被覆盖');
  assert.equal(await check('status').inputValue(), 'unverified');
  await field('title').fill('偏置基线 V2 沙盒演进');
  await field('attested').check();
  const v2Stage = await post('stage');
  assert.equal(v2Stage.sent.proposal.domain, 'circuit');
  assert.equal(v2Stage.sent.proposal.baseHash, baseStage.data.sha);
  console.log('PASS 审阅意见带入知识卡及理由复原后 Escape 均确认，切换附件同步本机位置并撤销核验');
  await nav('review');
  await tile.waitFor();
  // Simulate a teammate holding the layout seat. Neither publishing nor sending is required.
  const state = await read('state', ''), reviews = await read('reviews', '');
  const me = { memberId: 'mine', domains: ['circuit'], name: '甲' };
  const collab = { ...state.collab, enabled: true, isHost: true, me, memberId: me.memberId,
    members: [me, { memberId: 'theirs', domains: ['layout'], name: '乙' }],
    conflicts: [], demands: [], takeovers: [], cardProposals: [], history: [] };
  const approved = { ...reviews.items.find((x) => x.id === staged.data.id), state: 'approved', isCurrent: true, updatedAt: '2026-01-02', major: 3 };
  reviews.items.push({ ...approved, id: 'private', shared: false },
    { ...approved, id: 'team', shared: true, updatedAt: '2026-01-01', major: 2 });
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: { ...state, collab } }));
  await page.route('**/api/core?read=reviews*', (route) => route.fulfill({ json: reviews }));
  await loc('[data-do=refresh]').click();
  await loc('#nav [data-key=team]').waitFor();
  assert.deepEqual(await keys(), [...lifecycleKeys, 'team']);
  assert.equal(await loc('#teamSidebar [aria-label=各域共享接收版] [data-domain=layout] b').innerText(), 'V2');
  const label = '发送沙盒示意稿与协同需求';
  assert.equal(await tile.locator('[data-do=teamCoSync]').innerText(), label);
  await tile.locator('[data-do=reviewOpen]').click();
  assert.equal(await review('coSync').innerText(), label);
  await review('close').click();
  assert(await loc('#content').isVisible());
  console.log('PASS 6+1 导航、共享接收版、壳内审阅、沙盒起草候选与协同标签、携审阅意见修订架构');
}

async function lifecycleArchitecture(ui) {
  const { page, loc, field, read, post, project, nav } = ui;
  await nav('specs');
  await loc('[data-do=newSpecCard]').click();
  await field('kind').selectOption('target');
  await field('title').fill('输出电压');
  await field('body').fill('输出目标 1.2 V');
  await field('active').check();
  const { data: target } = await post('capture');
  await loc('#specTiles [data-card="' + target.id + '"]').waitFor();
  // An unversioned starter document seeds a real V1, then edit this stored version.
  const topology = { title: '降压芯片', application: { vin: '5V', vout: '1.2V' }, pins: [],
    blocks: [{ id: 'ctrl', name: '控制环', group: 'control', summary: '比较反馈电压', signals: ['VOS', 'PWM'] },
      { id: 'pwr', name: '驱动级', group: 'power', summary: '死区调节', signals: ['SW'] }],
    flows: [{ from: 'ctrl', to: 'pwr', label: 'PWM_DRV', kind: 'control' }] };
  const architecture = { title: '降压控制方案', goalRev: 1, topology, status: 'manual',
    markdown: '# 降压控制方案\n## 3.1 控制环（PWM）电路设计\n反馈按 VOS 采样，PWM 驱动功率管。\n## 驱动级\n核实死区。' };
  const routeArch = '**/api/core?read=architecture*';
  await page.route(routeArch, (route) => route.fulfill({ json: { projectId: project, architecture } }), { times: 1 });
  await nav('arch');
  await loc('[data-do=editArch]').click();
  await field('reason').fill('合成架构验证');
  const { sent: initial, data: saved } = await post('saveArchitecture');
  assert(!Object.hasOwn(initial, 'baseRev'));
  assert.equal(saved.rev, 1);
  await loc('#goalChip').filter({ hasText: '目标 R1 · 架构 V1' }).waitFor();
  assert.equal((await read('architecture')).architecture.rev, 1);
  await loc('[data-do=editArch]').click();
  await field('reason').fill('基于已存入的架构稿补充核验');
  const edit = await post('saveArchitecture');
  assert.deepEqual([edit.sent.baseRev, edit.data.rev], [1, 2]);
  await loc('#goalChip').filter({ hasText: '目标 R1 · 架构 V2' }).waitFor();
  const raw = await read('architecture');
  assert.equal(raw.architecture.rev, 2);
  // With the pre-Wave-5 backend the cockpit must read the real saved topology just once per revision.
  const projected = Array.isArray((await read('state')).architectures[0].blocks);
  const reads = [];
  const recordArch = (request) => {
    const params = new URL(request.url()).searchParams;
    if (params.get('read') === 'architecture') reads.push([params.get('project'), params.get('rev')]);
  };
  page.on('request', recordArch);
  for (let i = 0; i < 2; i++) {
    await nav('home');
    await loc('#moduleCoverageMap .module-pill[data-key=ctrl][data-tier=pending]').waitFor();
    assert.match(await loc('#moduleCoverageMap').innerText(), /已覆盖 0 \/ 2 个片内模块/);
    await nav('specs');
  }
  page.off('request', recordArch);
  assert.deepEqual(reads, projected ? [] : [[project, '2']]);
  console.log('PASS 主控台读取隔离服务已保存的 V2 片内拓扑 · ' + (projected ? '快照直读' : '按项目与版本缓存'));
  const card = loc('#specTiles [data-card="' + target.id + '"]');
  await openSpec(card);
  await card.locator('[data-do=edit]').click();
  await field('body').fill('输出目标 1.5 V');
  await field('reason').fill('更正输出电压');
  await field('active').check();
  await post('revise');
  await loc('#goalChip').click();
  await field('goal').fill('更新降压输出目标，核对功率管与环路边界。');
  await field('reason').fill('合成目标修订');
  await post('goal');
  await loc('#goalChip').filter({ hasText: '目标 R2 · 架构 V2' }).waitFor();
  // Manual drafts have no frozen dispatch references. Replay one R1 pin against the revised K001.
  assert.equal((await read('architecture')).architecture.goalOutdated, true);
  const updatedSpecs = [{ id: target.id, code: target.code, title: '输出电压', pinnedRev: 1, currentRev: 2, state: 'active', stale: false }];
  await page.route(routeArch, (route) => route.fulfill({ json: { ...raw, architecture: {
    ...raw.architecture, updatedSpecs, goalOutdated: true, currentGoalRev: 2,
  } } }));
  await nav('arch');
  const banner = loc('.arch-spec-update');
  assert.match(await banner.innerText(), /K001 R1→R2/);
  assert.match(await banner.innerText(), /目标 R1→R2/);
  assert(await loc('.arch-document').isVisible());
  await loc('[data-do=refreshArchFromSpecs]').click();
  const task = loc('#flowForm [name=task]'), delivery = loc('#flowForm [name=deliveryTarget]:checked');
  assert.equal(await delivery.inputValue(), 'architecture');
  assert.match(await task.inputValue(), /项目架构 V2/);
  assert.equal(await loc('#flowForm [data-policy="' + target.id + '"]').inputValue(), 'include');
  for (const section of [false, true]) {
    await nav('arch');
    if (!section) await loc('.arch-svg-block[data-key=ctrl]').press('Enter');
    const launch = loc(section ? '.arch-document h2 [data-do=designArchSection]' :
      '#archBlockInspector [data-do=designArchModule]').first();
    page.once('dialog', (dialog) => /任务草稿/.test(dialog.message()) ? dialog.accept() : dialog.dismiss());
    await launch.click();
    assert.equal(await delivery.inputValue(), 'cards');
    assert((await task.inputValue()).includes(section ? '开展「控制环（PWM）电路设计」' : '开展「控制环」'));
    assert.match(await task.inputValue(), /比较反馈电压\nVOS · PWM\n控制环 → PWM_DRV → 驱动级/);
    assert.deepEqual(await loc('#flowForm [name=workers]:checked').evaluateAll((nodes) => nodes.map((n) => n.value).sort()),
      ['design', 'rd_budget']);
  }
  await page.unroute(routeArch);
  await nav('memory');
  assert.equal(await loc('#content [data-do=archiveProject], #content [data-do=goal]').count(), 0);
  await loc('#content [data-do=knowledge]').click();
  const drawer = loc('#knowledgeDrawer[aria-label="依据与变更影响"]');
  await drawer.locator('.ck-root[data-view=evolution]').waitFor();
  assert.deepEqual(await drawer.locator('[data-ck-view]').evaluateAll((nodes) => nodes.map((n) => n.dataset.ckView)), ['evolution']);
  await drawer.locator('.ck-close').click();
  // Archive two additional cards together so one category spans both columns.
  const lessons = [];
  for (const body of ['复核高温下的驱动余量。', '复核负载阶跃与恢复时间。']) {
    await loc('[data-do=newCard]').click();
    await field('kind').selectOption('lesson');
    await field('body').fill(body);
    const { data } = await post('capture');
    lessons.push(data.id);
    await loc('#tiles [data-card="' + data.id + '"]').waitFor();
  }
  await nav('specs');
  await loc('#content [data-do=archiveProject]').filter({ hasText: '项目管理与结项归档' }).click();
  for (const id of lessons) await loc('#panel [data-archive-cat="' + id + '"]').selectOption('lessons');
  await field('confirmName').fill(projectName);
  await post('archiveAndDeleteProject');
  const sealed = loc('#archiveDetail details.archive-architecture');
  await sealed.locator('summary').filter({ hasText: '封存项目架构与典型应用拓扑 · V2' }).click();
  assert.deepEqual(await loc('#libraryFilters [data-do=libFilter]').allTextContents(),
    ['本项目模块经验 0', '本人跨项目知识 0', '历史结项存档 1']);
  for (const id of ['archiveLookup', 'archiveTierSel', 'archiveCatFilters', 'archiveList', 'archiveDetail'])
    assert(await loc('#' + id).isVisible(), id);
  assert.match(await sealed.locator('.arch-document').innerText(), /VOS 采样/);
  assert.equal(await sealed.locator('svg').count(), 1);
  assert.equal(await sealed.locator('[data-do=designArchSection], [data-do=distillArchSection]').count(), 0);
  const groups = loc('#archiveDetail .archive-group .spec-deck-cols');
  const cards = groups.locator('.spec-index-card'), heads = cards.locator('[data-do=toggleArchiveCard]');
  const all = loc('#archiveDetail .archive-overview .buttonbar [data-do=toggleAllArchiveCards]');
  assert.equal(await groups.count(), 2);
  assert.equal(await groups.locator('.spec-deck-col').count(), 4);
  assert.equal(await heads.count(), 3);
  assert.equal(await cards.locator('.spec-index-body[hidden]').count(), 3);
  assert.equal(await all.innerText(), '展开全部');
  await heads.last().click();
  assert.equal(await heads.last().getAttribute('aria-expanded'), 'true');
  assert.equal(await cards.locator('.spec-index-body:visible').count(), 1);
  await all.click();
  assert.equal(await all.innerText(), '叠放收起');
  assert.equal(await cards.locator('.spec-index-body:visible').count(), 3);
  assert.equal(await cards.locator('[data-do=restoreArchiveCard][data-library=personal]:visible').count(), 2);
  await heads.first().click();
  const mounted = await sealed.elementHandle(), archiveState = await read('state', '', '');
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: archiveState }), { times: 1 });
  await waitForDeskPoll(page);
  assert(await mounted.evaluate((el) => el.isConnected && el.open), '不重复加载未变化的存档');
  await loc('#archiveList [data-do=selectArchive]').first().click();
  await all.waitFor();
  assert.equal(await all.getAttribute('aria-expanded'), 'true');
  assert.deepEqual(await heads.evaluateAll((rows) => rows.map((r) => r.getAttribute('aria-expanded'))), ['false', 'true', 'true']);
  assert.equal(await cards.locator('.spec-index-body:visible').count(), 2);
  await sealed.locator('summary').click();
  await lifecycleWidths(ui, '封存架构与存档卡片');
  await all.click();
  assert.equal(await cards.locator('.spec-index-body[hidden]').count(), 3);
  // In browsers without reading-flow each archive group must reflow, preserving keyboard focus.
  await page.evaluate(() => {
    const supports = CSS.supports.bind(CSS);
    CSS.supports = (...args) => args[0] === 'reading-flow' ? false : supports(...args);
  });
  const focused = await heads.last().elementHandle();
  await focused.focus();
  for (const [width, columns] of [[920, 1], [1540, 2]]) {
    await page.setViewportSize({ width, height: 975 });
    await page.waitForFunction((n) => [...document.querySelectorAll('#archiveDetail .spec-deck-cols')]
      .every((deck) => deck.childElementCount === n), columns);
    assert(await focused.evaluate((el) => el === document.activeElement));
  }
  const item = loc('#archiveList [data-do=selectArchive]').first();
  const replay = await read('archive', await item.getAttribute('data-key'), '');
  const archive = replay.archive || replay;
  // Replay a sealed diagram dense enough to exercise real non-trunk signal visibility.
  archive.latestArchitecture = { ...raw.architecture, topology: ui.topologies.v2 };
  await page.route('**/api/core?read=archive&*', (route) => route.fulfill({ json: replay }), { times: 1 });
  await item.click();
  await sealed.locator('summary').click();
  const wrap = sealed.locator('.arch-diagram-wrap'), branches = wrap.locator('.arch-svg-flow[data-trunk=false]');
  const mode = (key) => sealed.locator('[data-do=setArchEdgeMode][data-key=' + key + ']');
  assert.equal(await wrap.locator('.arch-svg-block[data-do], .arch-svg-block[tabindex]').count(), 0);
  assert.equal(await wrap.locator('.arch-svg-flow').count(), 17);
  assert((await branches.count()) > 0);
  assert.equal(await wrap.getAttribute('data-edge-mode'), 'trunk');
  assert.equal(await mode('trunk').getAttribute('aria-pressed'), 'true');
  for (const key of ['all', 'trunk']) {
    await mode(key).click();
    assert.equal(await wrap.getAttribute('data-edge-mode'), key);
    assert.equal(await mode(key).getAttribute('aria-pressed'), 'true');
    assert.equal(await mode(key === 'all' ? 'trunk' : 'all').getAttribute('aria-pressed'), 'false');
    assert(await branches.evaluateAll((els, all) => els.every((el) => (Number(getComputedStyle(el).opacity) > 0) === all),
      key === 'all'));
  }
  archive.latestArchitecture = { ...raw.architecture, topology: { pins: [null], blocks: {}, flows: null } };
  await page.route('**/api/core?read=archive&*', (route) => route.fulfill({ json: replay }), { times: 1 });
  await item.click();
  await sealed.locator('summary').click();
  await sealed.locator('.attn').filter({ hasText: '已跳过框图渲染' }).waitFor();
  assert.match(await sealed.locator('.arch-document').innerText(), /VOS 采样/);
  assert.equal(await sealed.locator('svg').count(), 0);
  assert(await loc('#archiveDetail .archive-group').count() > 0);
  console.log('PASS 局部刷新、模块及章节设计、追溯抽屉、封存架构与 SVG 回放（模拟冻结引用）');
}

// A committed poll replaces the navigation counters, even when the active page stays mounted.
async function waitForDeskPoll(page, automatic = false) {
  const nav = await page.locator('#nav [data-key=flow]').elementHandle();
  if (!automatic) await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await page.waitForFunction((button) => !button.isConnected, nav);
}

async function composePolling({ page, loc, nav, read, post, panel }) {
  const snapshot = await read('state'), reviews = await read('reviews');
  const step = { id: 'W-001', worker: 'design', state: 'running', phase: 'work', coreRefs: [] };
  const run = { id: 'R-001', steps: [step], state: 'running', task: '后台作业', flow: 'design', done: 0, reasons: [] };
  snapshot.runs = [run, ...Array.from({ length: 24 }, (_, i) => ({
    ...run, id: 'old-' + i, task: '已完成 ' + i, done: 1, state: 'done', steps: [{ ...step, state: 'done' }],
  }))];
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: snapshot }));
  await page.route('**/api/core?read=reviews*', (route) => route.fulfill({ json: reviews }));
  await nav('flow');
  await waitForDeskPoll(page);
  const form = loc('#flowForm'), task = form.locator('[name=task]'), target = form.locator('[name=deliveryTarget]:checked');
  const grant = form.locator('[name=authorizeSystem]'), roots = form.locator('[name=systemRoots]');
  const directory = 'D:\\Synthetic\\ChipA\nD:\\Synthetic\\Chip B';
  assert.deepEqual(await form.locator('[name=workers]:checked').evaluateAll((rows) => rows.map((r) => r.value)), ['design']);
  assert.equal(await target.inputValue(), 'cards');
  await form.locator('#systemRead summary').click();
  await grant.check();
  await roots.fill(directory);
  await grant.uncheck();
  await task.fill('核对增益预算');
  const original = await form.elementHandle(), rail = loc('.flow-rail');
  const scroll = await rail.evaluate((el) => { el.scrollTop = 80; return el.scrollTop; });
  assert(scroll > 0);
  run.task = '后台作业有进展';
  await waitForDeskPoll(page, true); // Real 1.8 s busy timer, without a forced refresh.
  assert.match(await rail.innerText(), /后台作业有进展/);
  assert.equal(await rail.evaluate((el) => el.scrollTop), scroll);
  await task.blur();
  await page.waitForTimeout(220);
  assert(await original.evaluate((el) => el.isConnected), '无关轮询不能排入离焦重绘');

  // A changed goal must be applied after leaving the form, never during a long press on a label.
  await task.focus();
  snapshot.project.rev++;
  await waitForDeskPoll(page);
  await form.locator('#systemRead label.check span').click({ delay: 250 });
  assert(await grant.isChecked());
  assert.equal(await roots.inputValue(), directory);
  await grant.uncheck();
  await form.locator('#systemRead summary').click({ delay: 220 });
  assert(await original.evaluate((el) => el.isConnected));
  await form.locator('#systemRead summary').blur();
  await form.locator('#flowDetailPanel small').filter({ hasText: '目标 R2' }).waitFor();
  assert.equal(await roots.inputValue(), directory);
  assert(!await grant.isChecked());
  const preview = await post('preview', loc('#preview'));
  assert(!('systemRoots' in preview.sent.spec) && !('draftSystemRoots' in preview.sent.spec));
  await panel.locator('.actions [data-do=close]').click();
  await page.route(/\/api\/core\??$/, (route) => route.request().postDataJSON()?.action === 'planTask'
    ? route.fulfill({ json: { source: 'ai', engine: '合成样本', plan: {
      flow: 'design', task: '专项分析', deliveryTarget: 'analysis', workers: ['design'],
    } } }) : route.fallback());
  await loc('#draftPlanBtn').click();
  await loc('#planSummary [data-do=quickPreviewFlow]').waitFor();
  assert.equal(await target.inputValue(), 'analysis');
  await task.fill('补充顶层架构的增益预算');
  await form.locator('[name=workers][value=architect]').check();
  await loc('#roughIdea').fill('复核电压范围');
  assert.equal(await target.inputValue(), 'analysis');
  await form.locator('[name=flow][value=distill]').check();
  assert(await form.locator('#deliveryTargetRow').isHidden());
  await form.locator('[name=flow][value=design]').check();
  assert.equal(await target.inputValue(), 'analysis');
  await form.locator('[name=deliveryTarget][value=cards]').check();
  await task.fill('人工选择架构相关经验');
  assert.equal(await target.inputValue(), 'cards');
  reviews.sandboxes = [{ id: 'S-001', subject: '合成沙盒', title: '参考选项', rev: 1, sha: 'a'.repeat(64) }];
  await waitForDeskPoll(page);
  await task.blur();
  await form.locator('[name=basis] option[value^="S-001|1|"]').waitFor({ state: 'attached' });
  assert.equal(await roots.inputValue(), directory);
  assert.equal(await target.inputValue(), 'cards');

  await nav('review');
  const cache = loc('.pmic-maint-drawer');
  await cache.locator(':scope > summary').click();
  run.task = '仅后台任务推进';
  await waitForDeskPoll(page);
  assert(await cache.evaluate((el) => el.open));
  for (const [area, selector] of [['specs', '#specLookup'], ['memory', '#lookup']]) {
    await nav(area);
    const input = await loc(selector).elementHandle();
    await input.focus();
    await waitForDeskPoll(page);
    await loc(selector).blur();
    await page.waitForTimeout(200);
    assert(await input.evaluate((el) => el.isConnected), area + ' 离焦不重绘');
    snapshot.version++;
    snapshot.project.rev++;
    await waitForDeskPoll(page);
    assert(await input.evaluate((el) => el.isConnected), area + ' 升版原位刷新');
    if (area === 'specs') assert.match(await loc('#specsTopBand').textContent(), /R3/);
  }
  console.log('PASS 1.8 秒后台轮询、长按点击、未授权目录草稿隔离、专项分析建议与人工选择、图纸及知识页原位更新');
}

async function cockpitProgress(ui) {
  // Replay Wave-5 projections on one isolated desk. Other desks retain real state and batch APIs.
  const { page, loc, nav, field, panel, read, project } = ui;
  const snapshot = await read('state'), reviews = await read('reviews');
  const blocks = [
    { id: 'otp', group: 'protect', name: '过温关断 (Thermal Protection)', signals: ['OTP'] },
    { id: 'clock', group: 'control', name: '自适应时钟', summary: '限定最短周期', signals: ['EN', 'CLK'] },
    { id: 'ea', group: 'control', name: '误差放大与COT控制核' },
    { id: 'drv', group: 'power', name: '高侧驱动与自举 (HS Driver)' },
    { id: 'bias', group: 'analog', name: '带隙基准' },
    { id: 'supply', group: 'analog', name: '电源与反馈/保护' },
    { id: 'chop', group: 'analog', name: '斩波与自校准' },
    { id: 'lock', group: 'analog', name: '欠压闭锁（UVLO）' },
    { id: 'trim', group: 'analog', name: '修调与校准（Trimming）' },
    { id: 'pre', group: 'analog', name: '预充电与放电' },
  ];
  const architecture = { rev: 3, title: '降压控制', runId: 'R-001', status: 'manual', blocks, goalOutdated: true, staleRefCount: 1,
    flows: [{ from: 'clock', to: 'ea', label: 'CLK_DIV2', kind: 'control' }],
    openRisks: ['核对死区时间与负载', '量化时钟偏差', '补充损耗'] };
  const step = { id: 'W-002', rev: 1, state: 'done', phase: 'work', worker: 'design', context: '', goal: '列出预算',
    coreRefs: [{ id: 'K-001', rev: 1 }, { id: 'M-001', rev: 1 }], history: [{ kind: 'result', text: '合成报告', version: 1 }] };
  const run = { id: 'R-002', flow: 'design', state: 'done', done: 1, goalRev: 1, steps: [step], reasons: [],
    task: '依据项目架构 V3，开展「3.1 误差放大」子模块设计。\n职责与信号边界：\n自适应时钟 → CLK_DIV2 → 误差放大',
    deliveryTarget: 'cards', conclusionBrief: '待复核信号摆幅 ' + 'VIN_MAX_'.repeat(12), nextStep: '复核低温增益余量' };
  const card = { id: 'K-001', projectId: project, code: 'K001', library: 'project', kind: 'lesson', state: 'active',
    sourceJob: step.id, title: '电源参考电压', tags: ['带隙基准', '预充电'], rev: 1,
    excerpt: '反馈和保护，斩波，UVLO，修调与校准。', at: Date.now() };
  snapshot.cards = [card, { ...card, id: 'K-002', code: 'K002', state: 'retired', title: '过温关断' },
    { ...card, id: 'M-001', code: 'M001', projectId: '', library: 'personal', sourceJob: '', title: '过温关断' }];
  snapshot.architectures = [architecture];
  snapshot.runs = [run, { ...run, id: architecture.runId, deliveryTarget: 'architecture', steps: [{ ...step, id: 'W-001' }],
    task: '规划自适应时钟与过温关断', milestoneTitle: '芯片系统方案', conclusionBrief: '', producedCardCount: 0 }];
  reviews.items = [{ id: 'D-001', subject: '过温关断', title: '已退回', state: 'rejected', rev: 1, major: 1, sha: '0'.repeat(64) }];
  reviews.sandboxes = [{ id: 'S-001', subject: 'HS Driver', title: 'Short Circuit Protection', rev: 1, domain: 'circuit', sha: '1'.repeat(64) }];
  let archReads = 0;
  await page.route('**/api/core?read=architecture*', (route) => { archReads++; return route.continue(); });
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: snapshot }));
  await page.route('**/api/core?read=reviews*', (route) => route.fulfill({ json: reviews }));
  await page.route('**/api/core?read=run*', (route) => route.fulfill({ json: run }));
  await loc('[data-do=refresh]').click();
  const map = loc('#moduleCoverageMap'), milestones = loc('#runMilestones'), relays = loc('#nextStepRelays');
  const pills = map.locator('.module-pill[data-do=cockpitModule]');
  await pills.first().waitFor();
  assert.deepEqual(await pills.evaluateAll((nodes) => Object.fromEntries(nodes.map((n) => [n.dataset.key, n.dataset.tier]))),
    { otp: 'pending', clock: 'pending', ea: 'designed', drv: 'verified', bias: 'designed',
      supply: 'pending', chop: 'pending', lock: 'designed', trim: 'designed', pre: 'designed' });
  assert.match(await map.innerText(), /已覆盖 6 \/ 10 个片内模块/);
  const archNotice = loc('#inbox [data-kind=architecture]');
  assert.match(await archNotice.textContent(), /目标已升版/);
  assert.doesNotMatch(await archNotice.textContent(), /项依据有更新/);
  assert.deepEqual(await relays.locator('[data-do=relayDesignModule]').evaluateAll((nodes) => nodes.map((n) => n.dataset.key)),
    ['clock', 'otp']);
  assert.equal(await relays.locator('.relay-card').count(), 3);
  assert.equal(await relays.locator('[data-do=relayArchRisk]').count(), 0);
  assert.match(await relays.innerText(), /复核低温增益余量/);
  const title = milestones.locator('[data-do=run][data-key="R-002"]');
  assert.equal(await title.textContent(), '误差放大 · 子模块设计');
  const history = await milestones.textContent();
  assert.match(history, /第 2 轮[\s\S]*沉淀 1 张经验卡[\s\S]*第 1 轮[\s\S]*芯片系统方案[\s\S]*生成项目架构 V3/);
  assert.equal(await milestones.locator('.milestone-brief').textContent(), run.conclusionBrief);
  assert.doesNotMatch(history + await loc('#agentBoard').textContent(), /职责与信号边界|查看目标 R/);
  await lifecycleWidths(ui, '主控台模块地图与研发脉络');
  const allRuns = milestones.getByRole('button', { name: '全部 2 轮记录 →' });
  for (const button of [allRuns, title, map.locator('[data-key=ea]')]) {
    await button.click();
    await loc('#flowReader[data-runid="R-002"] [data-step="W-002"]').waitFor();
    await nav('home');
  }
  const reload = async () => {
    snapshot.version++;
    await loc('[data-do=refresh]').click();
    await loc('[data-do=refresh]:not([data-busy])').waitFor();
  };
  architecture.staleRefCount = 2;
  for (const state of ['running', 'review', 'failed', 'stopped', 'done']) {
    run.state = state;
    run.stale = state === 'done';
    await reload();
    assert.equal(await relays.locator('[data-do=relayNextStep]').count(), 0, '禁止接力 ' + (run.stale ? '旧版' : state));
    assert.equal(await relays.locator('[data-do=relayArchRisk]').count(), 1);
  }
  assert.match(await archNotice.textContent(), /目标已升版 · 1 项依据有更新/);
  // A read-only copy without an architecture offers history in place of project write actions.
  run.stale = false;
  const previousRoom = snapshot.collab;
  snapshot.collab = { ...previousRoom, enabled: true, members: [], me: null };
  snapshot.architectures = [];
  await reload();
  assert(await loc('#nav [data-key=team]').isVisible());
  assert.equal(await loc('#nav [data-key=team] .sideCount').count(), 0);
  const reviewRuns = relays.getByRole('button', { name: '查看 AI 作业 →' });
  assert.equal(await reviewRuns.getAttribute('data-key'), 'runs');
  await reviewRuns.click();
  await loc('#flowReader[data-runid="R-002"] [data-step="W-002"]').waitFor();
  await nav('home');
  snapshot.collab = previousRoom;
  snapshot.architectures = [architecture];
  await reload();
  const task = loc('#flowForm [name=task]');
  const replaceDraft = () => page.once('dialog', (d) => /任务草稿/.test(d.message()) ? d.accept() : d.dismiss());
  for (const button of [map.locator('[data-key=clock]'), relays.locator('[data-do=relayDesignModule][data-key=clock]')]) {
    await button.click();
    assert.match(await task.inputValue(), /项目架构 V3.*开展「自适应时钟」子模块设计[\s\S]*限定最短周期[\s\S]*EN · CLK[\s\S]*CLK_DIV2/);
    assert.equal(await loc('#flowForm [name=deliveryTarget]:checked').inputValue(), 'cards');
    await nav('home');
    replaceDraft();
  }
  await relays.locator('[data-do=relayNextStep]').click();
  assert.equal(await task.inputValue(), '接续上一轮「误差放大 · 子模块设计」的下一步建议：\n' + run.nextStep);
  assert.equal(await loc('#flowForm [data-policy="K-001"]').inputValue(), 'include');
  assert.equal(await loc('#flowForm [data-policy="M-001"]').inputValue(), 'auto');
  await nav('home');
  // A system plan can be followed by a module task. Neither its title nor its delivery target locks the relay.
  run.deliveryTarget = 'architecture';
  run.milestoneTitle = '全芯片架构规划';
  seedRunBasis(snapshot, run);
  await reload();
  replaceDraft();
  await relays.locator('[data-do=relayNextStep]').click();
  const target = loc('#flowForm [name=deliveryTarget]:checked');
  const workers = () => loc('#flowForm [name=workers]:checked').evaluateAll((nodes) => nodes.map((n) => n.value).sort());
  assert.equal(await target.inputValue(), 'cards');
  assert.deepEqual(await workers(), ['design', 'rd_budget']);
  await checkRunBasis(loc);
  await task.fill('改为复核顶层架构');
  assert.equal(await target.inputValue(), 'architecture');
  await loc('#flowForm select[data-policy^=basis-]').evaluateAll((els) =>
    els.forEach((e, i) => { e.value = i < 66 ? 'include' : 'exclude'; }));
  let planRequest;
  await page.route(/\/api\/core\??$/, (route) => {
    planRequest = route.request().postDataJSON();
    return route.fulfill({ json: { plan: { flow: 'design', task: '优化模块', workers: ['design'] } } });
  }, { times: 1 });
  await loc('#draftPlanBtn').click();
  await loc('#planSummary [data-do=quickPreviewFlow]').waitFor();
  assert.equal(planRequest.action, 'planTask');
  assert.deepEqual([planRequest.include.length, planRequest.exclude.length], [64, 64]);
  await nav('home');
  run.nextStep = '重新核对顶层模块划分';
  await reload();
  replaceDraft();
  await relays.locator('[data-do=relayNextStep]').click();
  assert.equal(await target.inputValue(), 'architecture');
  assert.deepEqual(await workers(), ['architect', 'rd_budget', 'rd_interface']);
  await nav('home');
  run.nextStep = '';
  reviews.items = reviews.sandboxes = [];
  snapshot.version++;
  await loc('[data-do=refresh]').click();
  replaceDraft();
  await relays.locator('[data-do=relayArchRisk]').click();
  assert.equal(await task.inputValue(), '依据项目架构 V3，专项核算并消解待验证风险：\n' + architecture.openRisks.slice(0, 2).join('\n'));
  assert.deepEqual(await loc('#flowForm [name=workers]:checked').evaluateAll((nodes) => nodes.map((n) => n.value).sort()),
    ['design', 'rd_budget']);
  await nav('home');
  assert.equal(await relays.locator('.relay-card').count(), 4);
  await relays.locator('[data-do=relayFirstSandbox]').click();
  await loc('#nav [data-key=review][aria-current=page]').waitFor();
  await field('subject').waitFor();
  assert.match(await panel.innerText(), /沙盒稿/);
  assert.equal(archReads, 0, '快照已含模块时不应额外请求架构全文');
  console.log('PASS 合成快照直读、模块三态、里程碑标题与资产、边界派工、依据隔离、风险接力和首份沙盒稿');
}

async function lifecycleInboxAndPolling(ui) {
  const { page, loc, nav, field, read, project } = ui;
  const snapshot = await read('state', ''), reviews = await read('reviews', '');
  const card = (code, kind, fields) => ({
    projectId: project, library: 'project', id: 'card-' + code, kind, code, rev: 1, title: code + ' 合成结论',
    state: 'active', excerpt: '只核对本机工作区', tags: [], at: Date.now(), ...fields,
  });
  snapshot.cards = [
    card('K001', 'target', { state: 'draft' }), card('K002', 'lesson', { state: 'draft' }),
    card('K003', 'lesson', { stale: true, staleReasons: ['上游已换版'] }),
    card('K004', 'rule', { chars: 24000 }), card('K005', 'lesson', { pinned: true }),
    card('M001', 'rule', { library: 'personal', projectId: '', pinned: true, chars: 24000 }),
  ];
  snapshot.architectures = [{ rev: 3, status: 'needs_decision', title: '控制边界', staleRefCount: 1, blocks: [] }];
  const step = { id: 'W-001', rev: 2, worker: 'design', phase: 'work', state: 'done', goal: '列出负载点',
    history: [{ kind: 'result', text: '第一版交付，边界待确认。', version: 1 }], coreRefs: [], context: '' };
  const asking = { ...step, id: 'W-002', worker: 'rd_budget', state: 'asking', history: [],
    pendingChoice: { question: '选择负载点', why: '验证条件待确认', multi_select: false,
      options: [{ id: 'a', label: '100 mA', tradeoff: '轻载' }, { id: 'b', label: '2 A', tradeoff: '满载' }] } };
  const run = { id: 'R-001', flow: 'design', task: '核对设计边界', goalRev: 1, accept: '列出工况',
    updated: Date.now(), done: 1, state: 'asking', reasons: [], stale: false, steps: [step, asking], deliveryTarget: 'cards' };
  snapshot.runs = [run, ...['failed', 'blocked', 'review', 'running'].map((state, i) => ({
    ...run, id: 'R-' + (i + 2), state, summaryPaused: state === 'review', task: '状态 ' + state,
    steps: [{ ...step, id: 'W-' + (i + 3), state, history: [] }],
  }))];
  const material = { id: 'D-old', title: '较早改动', subject: '偏置', rev: 1, sha: '0'.repeat(64),
    major: 1, state: 'proposed', sourceJob: step.id, comparison: { rows: [] }, updatedAt: '2026-01-01' };
  reviews.items = [material, { ...material, id: 'D-new', sourceJob: '', state: 'approved', isCurrent: true, updatedAt: '2026-01-02' }];
  await page.route('**/api/core?read=state*', (route) => route.fulfill({ json: snapshot }));
  await page.route('**/api/core?read=reviews*', (route) => route.fulfill({ json: reviews }));
  await page.route('**/api/core?read=run*', (route) => route.fulfill({ json: run }));
  await loc('[data-do=refresh]').click();
  await loc('#inboxMore').click();
  const todo = loc('#inbox .inbox-card');
  assert(await loc('#liveRunPanel #runNow .agent-group[data-run="R-001"]').isVisible());
  assert.equal(await loc('#inbox .chip.warn#inboxCount').innerText(), '9');
  await lifecycleWidths(ui, '主控台进行中作业与展开待办');
  assert.deepEqual(await todo.evaluateAll((nodes) => nodes.map((n) => n.dataset.kind).sort()),
    ['architecture', 'choice', 'drafts', 'drafts', 'review', 'run', 'run', 'run', 'stale']);
  for (const text of ['规格待核 1 条', '模块经验待核 1 条', '汇总暂停', '未完成', '受阻', '项目架构 V3', '1 项依据有更新'])
    assert((await loc('#inbox').innerText()).includes(text), '待你处理缺少 ' + text);
  assert.deepEqual(await loc('#nav .sideCount').allTextContents(), ['9', '1', 'V3', '1', '3', '5']);
  assert.deepEqual(await loc('#changeSpot [data-do=inspect]').evaluateAll((nodes) => nodes.map((n) => n.dataset.key)), ['D-new', 'D-old']);
  assert.doesNotMatch(await loc('#outputs').innerText(), /本轮产出|M001/);
  await nav('flow');
  const basis = (id) => loc('[data-policy="card-' + id + '"]');
  assert.equal(await loc('#budget').inputValue(), '16000', '跨项目固定规则与未固定的项目经验不应占用常驻预算');
  for (const key of ['M001', 'K004']) {
    assert.deepEqual(await optionValues(basis(key)), ['auto', 'include', 'exclude']);
    assert.equal(await basis(key).inputValue(), 'auto');
  }
  assert.deepEqual(await basis('M001').locator('option').allTextContents(), ['默认不自动带入', '手动随包带入', '本轮排除']);
  assert.match(await loc('#flowForm').textContent(), /默认不外发，仅手动选为「手动随包带入」时随工作包发给所选模型/);
  assert.equal(await basis('K005').count(), 0);
  assert.match(await loc('#flowForm .lineage').filter({ hasText: 'K005' }).textContent(), /项目固定/);
  assert.deepEqual(await loc('.flow-rail h3').allTextContents(), ['进行中 · 1', '待拍板 · 2', '历史作业 · 2']);
  await loc('.flow-rail [data-do=selectFlowRun][data-key="R-001"]').click();
  const reader = loc('#flowReader'), choice = reader.locator('.choice-card'), input = choice.locator('textarea');
  const first = reader.locator('.task-block[data-step=W-001]');
  const poll = async (label) => {
    step.history[0].text = label;
    snapshot.version++;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await first.locator(':scope > pre.word').filter({ hasText: label }).waitFor();
  };
  await first.locator(':scope > summary').click();
  await choice.locator('[value=b]').check();
  const draft = '选满载，再查低温条件。';
  await input.fill(draft);
  await input.evaluate((el) => el.setSelectionRange(1, 3));
  const handle = await input.elementHandle(), scroll = await reader.evaluate((el) => el.scrollTop);
  await poll('第二版交付，条件仍待确认。');
  assert.deepEqual(await handle.evaluate((el) => [el === document.activeElement, el.value, el.selectionStart, el.selectionEnd]),
    [true, draft, 1, 3]);
  assert.equal(await reader.evaluate((el) => el.scrollTop), scroll);
  assert(await choice.locator('[value=b]').isChecked());
  await first.getByRole('button', { name: '追问' }).click();
  await field('note').fill('追问草稿');
  const note = await field('note').elementHandle();
  await poll('第三版交付，待答复。');
  assert(await note.evaluate((el) => el.isConnected && el === document.activeElement && el.value === '追问草稿'));
  assert.equal(await input.inputValue(), draft);
  assert(await choice.locator('[value=b]').isChecked());
  page.once('dialog', (d) => d.accept());
  await page.keyboard.press('Escape');
  await nav('home');
  assert.equal(await loc('#choiceSpot textarea').inputValue(), draft);
  console.log('PASS 合并待办与徽标、按更新时间排图纸、知识预算分层、轮询保留选择焦点与停靠追问');
}

async function batchKnowledge({ page, loc, nav, post, read, field, panel, project }) {
  const tile = (c) => loc('.spec-index-card[data-card="' + c.id + '"]');
  const cards = new Map();
  async function create(action, kind, fields, verdict, active = false) {
    await loc('[data-do=' + action + ']').click();
    await field('kind').selectOption(kind);
    for (const [name, value] of Object.entries(fields)) await field(name).fill(value);
    if (active) await field('active').check();
    const { sent, data } = await post('capture');
    await tile(data).waitFor();
    const c = { id: data.id, code: data.code, rev: 1, sent, verdict };
    cards.set(c.id, c);
    return c;
  }
  await nav('specs');
  const base = await create('newSpecCard', 'rule', { title: '参考电压', body: 'VREF 1.20 V' }, '', true);
  const conflict = await create('newSpecCard', 'rule', { title: '参考电压', body: 'VREF 1.25 V' }, 'conflict');
  const question = await create('newSpecCard', 'question', { title: '上电次序', body: '先上模拟电源还是数字电源？' }, 'needs_detail');
  const spec = await create('newSpecCard', 'target', { title: '输出纹波', body: '输出纹波 ≤ 10 mV', scope: '满载稳态' }, 'clean');
  await nav('memory');
  const experience = await create('newCard', 'lesson', { title: '版图保护环', body: '保护环就近接到安静地，避免跨越开关走线。' }, 'clean');
  const target = await create('newPersonalCard', 'lesson', lesson, '', true);
  const merge = await create('newPersonalCard', 'lesson', { ...lesson, body: lesson.body + extra }, 'merge');
  const personal = await create('newPersonalCard', 'lesson', { title: '封装备忘', body: '核实裸片角标与封装引脚排列方向。' }, 'clean');
  const local = await create('newPersonalCard', 'lesson', { title: '探针校准', body: '测量前短接探针并记录零点误差。' }, 'clean');

  for (const [part, pending] of [['specs', [conflict, question, spec]], ['project', [experience]], ['personal', [merge, personal, local]]]) {
    await nav('home');
    if (part === 'specs') assert(await loc('#nextStepRelays [data-do=pendingSpecs]').isVisible());
    const row = loc('#inboxRows [data-kind=drafts]').filter({ has: loc('h3 [data-key=' + part + ']') });
    const button = row.getByRole('button', { name: '去批量验核 →', exact: true });
    assert.equal(await button.getAttribute('data-key'), part);
    await button.click();
    const specs = part === 'specs', filters = loc(specs ? '#specFilters' : '#filters');
    if (!specs) assert(await loc('#libraryFilters [data-key=' + part + '][aria-pressed=true]').isVisible());
    await filters.locator('[data-key=draft][aria-pressed=true]').waitFor();
    const ids = await loc((specs ? '#specTiles' : '#tiles') + ' .spec-index-card').evaluateAll((nodes) => nodes.map((el) => el.dataset.card));
    assert.deepEqual(ids.sort(), pending.map((c) => c.id).sort());
    await filters.locator('[data-key=all]').click();
  }
  console.log('PASS 主控台「去批量验核」分别到达规格、项目经验与本人知识待核区');

  // Older backends may lack both endpoints. Never replace a supported response or mask a validation error.
  const command = /\/api\/core\??$/, required = process.env.AW_REQUIRE_BATCH_API === '1';
  let simulated = false;
  async function legacyBatch(route) {
    const d = route.request().postDataJSON();
    // route.fetch() runs in Playwright's request context. Preserve the fixture's same-origin POST.
    const headers = { ...route.request().headers(), origin: new URL(page.url()).origin, 'sec-fetch-site': 'same-origin' };
    if (d?.action === 'batchAnalyzeKnowledge') {
      const response = await route.fetch({ headers });
      if (response.status() !== 400 || !['请指定有效的工作台操作。', '知识库操作无效。'].includes((await response.json()).error))
        return route.fulfill({ response });
      simulated = true;
      const items = d.cardIds.map((id) => {
        const { code, rev, verdict, sent } = cards.get(id);
        return { id, code, rev, verdict, adoptable: verdict === 'clean', summary: '隔离验核 ' + code,
          suggestedKind: sent.kind, suggestedTags: ['合成工况'],
          questions: id === question.id ? ['请明确上电顺序'] : [],
          conflicts: id === conflict.id ? [{ code: base.code, issue: '基准电压不一致' }] : [],
          combined: id === merge.id ? { targetId: target.id, targetRev: target.rev, targetCode: target.code,
            title: lesson.title + '及采样', body: sent.body, scope: lesson.scope + '，稳态后',
            tags: [lesson.tags, '采样'], summary: '补充采样条件' } : null };
      });
      return route.fulfill({ json: { ok: true, source: 'template', engine: '本机工程规则', items } });
    }
    if (!simulated || d?.action !== 'batchAdoptCards' || d.items.length !== 1) return route.fallback();
    // Persist the single selected card in the isolated fixture so refresh and history stay real.
    const { id, rev } = d.items[0], { sent, code } = cards.get(id);
    const saved = await route.fetch({ headers, postData: { ...sent, action: 'revise', id, rev, state: 'active',
      requestId: d.requestId, reason: d.reason, checkProjectConflict: true } });
    if (!saved.ok()) return route.fulfill({ response: saved });
    return route.fulfill({ json: { ok: true, projectId: project, adoptedCount: 1,
      adopted: [{ id, code, rev: rev + 1, kind: sent.kind, state: 'active', library: d.library }] } });
  }
  async function analyze(pmicModule, library, pending) {
    const prefix = pmicModule === 'specs' ? '#specBatch' : '#memBatch';
    const trigger = loc(prefix + 'Trigger [data-do=batchAnalyzeCards][data-key=' + pmicModule + ']');
    assert.match(await trigger.innerText(), library === 'personal' ? /本机批量分类与查重验核/ : /AI 批量分类与查重验核/);
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.request().method() === 'POST' && r.request().postDataJSON().action === 'batchAnalyzeKnowledge'),
      trigger.click(),
    ]);
    const result = await res.json(), sent = res.request().postDataJSON();
    assert(res.ok() && result.ok, 'batchAnalyzeKnowledge ' + res.status() + ' ' + (result.error || ''));
    assert.deepEqual([sent.projectId, sent.pmicModule, sent.library], [project, pmicModule, library]);
    assert.deepEqual([...sent.cardIds].sort(), pending.map((c) => c.id).sort());
    if (library === 'personal') assert.deepEqual([result.source, result.engine], ['template', '本机工程规则']);
    const bar = loc(prefix + 'Bar');
    await bar.filter({ hasText: '批量验核完成' }).waitFor();
    const labels = { clean: '查重通过', conflict: '存在冲突', needs_detail: '需补细节', merge: '建议融合' };
    for (const c of pending) {
      const item = result.items.find((x) => x.id === c.id), card = tile(c);
      assert.equal(item.verdict, c.verdict, c.code + ' ' + item.summary);
      await card.locator('.spec-index-status .batch-verdict').filter({ hasText: labels[c.verdict] }).waitFor();
      assert.equal(await card.locator('.spec-index-head').getAttribute('aria-expanded'), String(!item.adoptable));
      assert.equal(await card.locator('.batch-card-check:checked').count(), Number(item.adoptable));
      if (!item.adoptable) assert(await card.locator('.batch-audit-detail').isVisible());
    }
    return { bar, items: result.items };
  }
  if (!required) await page.route(command, legacyBatch);
  try {
    // Only replay the seat status. The batch APIs, history reads and personal writes use the isolated service.
    const stateRoute = '**/api/core?read=state*';
    await page.route(stateRoute, async (route) => {
      const response = await route.fetch();
      if (response.status() !== 200) return route.fulfill({ response });
      const json = await response.json();
      json.collab = { ...json.collab, enabled: true, readOnly: true, me: null, members: [], online: false,
        conflicts: [], demands: [], takeovers: [], cardProposals: [], history: [] };
      return route.fulfill({ response, json });
    });
    await loc('[data-do=refresh]').click();
    await loc('#teamBadge').filter({ hasText: '本机只读' }).waitFor();
    assert.equal(await loc('[data-do=newCard]').count(), 0);
    const { items } = await analyze('memory', 'personal', [personal, merge, local]);
    await lifecycleWidths({ page, loc }, '本人知识批量验核');
    const combined = items.find((c) => c.id === merge.id).combined;
    assert.equal(combined.targetId, target.id);
    await tile(merge).locator('[data-do=openBatchMerge]').click();
    for (const name of ['title', 'body', 'scope']) assert.equal(await field(name).inputValue(), combined[name]);
    assert.equal(await field('tags').inputValue(), combined.tags.join('，'));
    assert.equal(await field('reason').inputValue(), (combined.summary || '融合待核卡') + '（源自待核 ' + merge.code + '）');
    assert.match(await panel.innerText(), /撤回/);
    assert(!await field('active').isChecked(), '批量融合不能沿用目标卡的已核实状态');
    await loc('#confirmAction').click();
    await loc('#panelError').filter({ hasText: '请核实融合后的内容并勾选生效' }).waitFor();
    await field('active').check();
    const merged = await post('revise');
    assert.deepEqual([merged.sent.id, merged.sent.rev, merged.sent.state, merged.sent.source],
      [target.id, target.rev, 'active', lesson.source]);
    await panel.waitFor({ state: 'hidden' });
    await tile(target).locator('.spec-file-no').filter({ hasText: 'R2' }).waitFor();
    assert.equal((await read('history', merge.id)).history.at(-1).state, 'draft');
    assert.equal(await tile(merge).locator('.batch-verdict, [data-do=openBatchMerge]').count(), 0,
      '现行卡升版后必须立即清理旧融合结果');
    await tile(personal).locator('.batch-card-check').uncheck();
    const adopted = await post('batchAdoptCards', loc('#memBatchBar [data-do=batchAdoptSelected]'));
    assert.deepEqual([adopted.sent.library, adopted.sent.items.map((item) => item.id)], ['personal', [local.id]]);
    await tile(local).locator('.spec-file-no').filter({ hasText: 'R2' }).waitFor();
    assert.equal((await read('history', local.id)).history.at(-1).state, 'active');
    await page.unroute(stateRoute);
    await loc('[data-do=refresh]').click();
    await loc('[data-do=newCard]').waitFor();
    await loc('#libraryFilters [data-key=project]').click();
    const projectBatch = await analyze('memory', 'project', [experience]);
    await projectBatch.bar.locator('[data-do=clearBatchAudit]').click();
    assert.equal(await loc('#tiles .batch-verdict').count(), 0);
    await loc('#memToggleAll').click();
    assert.equal(await tile(experience).locator('.spec-index-head').getAttribute('aria-expanded'), 'true');
    await loc('#libraryFilters [data-key=personal]').click();
    assert.equal(await loc('#tiles .batch-verdict').count(), 1, '清除项目结果不应清除本人的其余验核结果');
    assert.equal(await loc('#memToggleAll').innerText(), '展开全部');
    assert.equal(await tile(merge).locator('.spec-index-head').getAttribute('aria-expanded'), 'true');
    assert.equal(await tile(personal).locator('.spec-index-head').getAttribute('aria-expanded'), 'false');
    await loc('#libraryFilters [data-key=project]').click();
    assert.equal(await loc('#memToggleAll').innerText(), '叠放收起');
    await loc('#libraryFilters [data-key=personal]').click();
    await openMem(tile(personal));
    await tile(personal).locator('[data-do=edit]').click();
    await field('reason').fill('补充核对条件');
    await field('scope').fill('仅适用指定封装');
    await post('revise');
    await tile(personal).locator('.spec-file-no').filter({ hasText: 'R2' }).waitFor();
    assert.equal(await tile(personal).locator('.batch-verdict, [data-batch-select]').count(), 0);
    assert.equal(await loc('#memBatchBar [data-do=batchAdoptSelected]').count(), 0, '改版的草稿必须重新验核');

    await nav('specs');
    const { bar, items: specItems } = await analyze('specs', 'project', [conflict, question, spec]);
    await lifecycleWidths({ page, loc }, '规格批量验核');
    const box = tile(spec).locator('[data-batch-select="' + spec.id + '"]');
    const adopt = bar.locator('[data-do=batchAdoptSelected][data-key=specs]');
    assert(await box.evaluate((el) => !el.closest('button')));
    await box.uncheck();
    assert.equal(await tile(spec).locator('.spec-index-head').getAttribute('aria-expanded'), 'false');
    assert(await adopt.isDisabled());
    await bar.locator('[data-do=batchSelectAll]').click();
    assert(await box.isChecked() && await adopt.isEnabled());
    const apply = bar.locator('[data-batch-apply-suggested=specs]');
    assert(await apply.isChecked());
    // Lost transport before dispatch. No request reaches the server until the final click.
    async function disconnect() {
      await page.route(command, (route) => route.abort('failed'), { times: 1 });
      const [req] = await Promise.all([page.waitForEvent('requestfailed', (r) => command.test(r.url())), adopt.click()]);
      await bar.locator('[data-do=batchAdoptSelected]:enabled').waitFor();
      return req.postDataJSON();
    }
    const first = await disconnect(), retry = await disconnect();
    assert(first.requestId && first.requestId === retry.requestId, '重试沿用相同请求编号');
    const suggestion = specItems.find((x) => x.id === spec.id);
    assert.deepEqual(first.items, [{ id: spec.id, rev: 1, applySuggested: true,
      suggestedKind: suggestion.suggestedKind, suggestedTags: suggestion.suggestedTags }]);
    await apply.uncheck();
    await bar.locator('[data-batch-reason=specs]').fill('  核对合成工况  ');
    const { sent, data } = await post('batchAdoptCards', adopt);
    assert.notEqual(sent.requestId, first.requestId, '更改采纳选项后必须使用新请求编号');
    assert.deepEqual([sent.projectId, sent.library, sent.pmicModule, sent.reason], [project, 'project', 'specs', '核对合成工况']);
    assert.deepEqual(sent.items, [{ id: spec.id, rev: 1, applySuggested: false }]);
    assert.equal(data.adoptedCount, 1);
    await tile(spec).locator('.spec-file-no').filter({ hasText: 'R2' }).waitFor();
    assert.equal(await tile(spec).locator('.batch-verdict, .batch-card-check').count(), 0);
    assert.equal(await loc('#specTiles .batch-verdict').count(), 2);
    const latest = (await read('history', spec.id)).history.at(-1);
    assert.equal(latest.state, 'active');
    assert(latest.tags.includes('规格基线'));
    // Replay a stale flag change and a superseded reference without changing either audited card's own rev.
    const snapshot = await read('state');
    Object.assign(snapshot.cards.find((c) => c.id === conflict.id), { stale: true, staleReasons: ['依据变化'] });
    snapshot.cards.find((c) => c.id === question.id).refs = [{ id: spec.id, rev: 1 }];
    await page.route(stateRoute, (route) => route.fulfill({ json: snapshot }));
    await loc('[data-do=refresh]').click();
    await tile(conflict).and(loc('.stale')).waitFor();
    assert.equal(await loc('#specTiles .batch-verdict, #specBatchBar [role=status]').count(), 0);
    await page.unroute(stateRoute);
    if (required) assert(!simulated, '要求真实批量接口');
    console.log('PASS 批量验核、模拟只读项目下本人库融合与采纳、显式核实、分栏展开隔离和过期结果清理 · ' +
      (simulated ? '旧接口模拟批量回执，单卡真实修订' : '真实批量接口'));
  } finally {
    if (!required) await page.unroute(command, legacyBatch);
  }
}

async function pmicFivePlusOneLifecycle(browser) {
  await withDesk(browser, composePolling);
  await withDesk(browser, cockpitProgress);
  await withDesk(browser, lifecycleInboxAndPolling);
  await withDesk(browser, lifecycleReview);
  await withDesk(browser, lifecycleAnalysis, { analysis: true });
  await withDesk(browser, lifecycleArchitecture, { architecture: true });
}

(async () => {
  const browser = await chromium.launch({ executablePath: chrome, headless: true });
  try {
    console.log('Chrome ' + browser.version() + ' · PMIC 隔离桌面验收');
    await pmicFivePlusOneLifecycle(browser);
    await withDesk(browser, revisionEvidence);
    await withDesk(browser, activationAndNotes);
    await withDesk(browser, failedProjectSwitch);
    await withDesk(browser, twoTierArchitectureAndSmallCards, { architecture: true });
    await withDesk(browser, companionFeedbackDock);
    await withDesk(browser, retryRouting);
    await withDesk(browser, staleArchitectureReview);
    await withDesk(browser, contextBudget, { startAtWelcome: true });
    await withDesk(browser, specDeck);
    await withDesk(browser, batchKnowledge, { batch: true });
    await withDesk(browser, searchGuards);
    await withDesk(browser, quickReasons);
    await withDesk(browser, simplifyGoal, { startAtWelcome: true });
    await withDesk(browser, documentRecovery, { startAtWelcome: true });
    await withDesk(browser, documentUploads, { startAtWelcome: true });
    await withDesk(browser, importWarnings);
    await withDesk(browser, detachedSession);
    await withDesk(browser, async (ui) => { await specsAndKnowledgeSeparation(ui); await projectAuditRouting(ui); });
    await withDesk(browser, quickNoteAndDeferredRefresh);
    await withDesk(browser, conversionGuards);
    await withDesk(browser, approverMerge);
    await withDesk(browser, async (ui) => { await conversions(ui); await projectChanges(ui); });
    await withDesk(browser, async (ui) => { await merge(ui); await drawings(ui); await workerConversions(ui); });

    // withDesk's original scenarios allow either no jobs or one two-step technical job.
    // Use the same core_fixture and browser with a separate queue for the three-step layout run.
    async function withAssistantDesk(test, scenario) {
      const script = `
import json, os, sys, tempfile, time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from core_fixture import fixture

with tempfile.TemporaryDirectory(prefix="aw-pa-ui-") as home, patch.dict(
    os.environ, USERPROFILE=home, HOME=home
), patch("server.PMIC_ONLY", True), fixture() as (srv, desk, calls):
    from test_pmic_assistant_and_cutin import ANSWER, QUESTION, isolated_cadence_paths
    from core_service import ASSISTANT_SCHEMA
    service = srv.core()
    assert service.pmic_only
    def create(name):
        return service.operate(dict(action="project", name=name, goal="核对驱动时序", requestId=uuid4().hex))["id"]
    prompts = []
    deliver = desk.execute
    def execute(prompt, progress, stop, schema):
        if schema != ASSISTANT_SCHEMA:
            return deliver(prompt, progress, stop, schema)
        prompts.append(prompt)
        return dict(engine="synthetic", text=json.dumps(dict(text=ANSWER, suggestedPreset="circuit", cardTitle="死区优化")))
    desk.execute = execute
    config = dict(origin=srv.origin, ticket=srv.access.issue(), home=home)
    if sys.argv[1] == "assistant":
        other = create("跨项目 Buck 复核")
        spec = dict(projectId=other, task="检查跨项目栅极互锁", flow="technical", deliveryTarget="analysis")
        run = service.dispatch(dict(action="dispatch", spec=spec, confirmed=True, requestId=uuid4().hex,
                                    digest=service.preview(spec)["digest"]))
        deadline = time.monotonic() + 15
        while service.state(other)["runs"][0]["state"] in ("queued", "running", "waiting"):
            assert time.monotonic() < deadline, "跨项目合成作业未结束"
            time.sleep(0.03)
        config.update(other=other, runId=run["id"], question=QUESTION, answer=ANSWER)
    config["project"] = create("芯助本项目")
    with isolated_cadence_paths(Path(home)):
        print(json.dumps(config), flush=True)
        sys.stdin.read()
    if sys.argv[1] == "assistant":
        assert len(prompts) == 1 and QUESTION in prompts[0]
        assert [c["phase"] for c in calls] == ["work", "check", "work", "work", "check"]
    else:
        assert not prompts and not calls and not desk.rows
`;
      const child = spawn('py', ['-B', '-X', 'utf8', '-c', script, scenario], {
        cwd: __dirname, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1', GEMINI_API_KEY: '', GOOGLE_API_KEY: '' },
      });
      const exit = once(child, 'close'), errors = [];
      let ctx, ticket, failure;
      try {
        const lines = readline.createInterface({ input: child.stdout });
        const [line] = await Promise.race([once(lines, 'line'), exit.then(() => { throw Error('芯助隔离服务启动失败'); })]);
        const cfg = JSON.parse(line), { origin, project } = cfg;
        ticket = cfg.ticket;
        assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
        assert(![8743, 18743, 18745, 18746].includes(Number(new URL(origin).port)));
        ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
        ctx.setDefaultTimeout(8000);
        await ctx.route('**/*', (route) => {
          if (route.request().url().startsWith(origin + '/')) return route.continue();
          errors.push('非隔离请求');
          return route.abort();
        });
        const page = await ctx.newPage(), loc = (selector) => page.locator(selector);
        page.on('pageerror', (err) => errors.push(err.message));
        await page.goto(origin + '/entry#' + ticket);
        await loc('#captureText').waitFor();
        if (await loc('#project').inputValue() !== project) await loc('#project').selectOption(project);
        await loc('#shell:not([inert]) #captureText').waitFor();
        const read = (pid = project) => page.evaluate(async (id) =>
          (await fetch('/api/core?read=state&project=' + encodeURIComponent(id))).json(), pid);
        // Read-only scans and assistant messages need no mutation requestId.
        const post = async (action, button) => {
          const [response] = await Promise.all([
            page.waitForResponse((r) => new URL(r.url()).pathname === '/api/core' &&
              r.request().method() === 'POST' && r.request().postDataJSON().action === action),
            button.click(),
          ]);
          const data = await response.json();
          assert(response.ok() && data.ok, action + ' ' + (data.error || response.status()));
          return { sent: response.request().postDataJSON(), data };
        };
        await test({ page, loc, read, post, ...cfg });
        assert.deepEqual(errors, []);
      } catch (err) {
        failure = err;
        if (ticket) err.message = err.message.replaceAll(ticket, '[redacted]');
        throw err;
      } finally {
        await ctx?.close();
        child.stdin.end();
        const [status] = await exit;
        if (!failure) assert.equal(status, 0, '芯助隔离服务或合成执行器调用次数异常');
      }
    }

    await withAssistantDesk(async function floatingAssistant({ page, loc, read, post, project, other, runId, question, answer }) {
      const fab = loc('#pmicAssistFab'), panel = loc('#pmicAssistPanel'), badge = loc('#pmicAssistBadge');
      const input = loc('#pmicAssistInput'), send = loc('#pmicAssistSend');
      await fab.waitFor();
      const [fabRect, sideRect] = await Promise.all([fab.boundingBox(), loc('.core-side').boundingBox()]);
      assert(fabRect && sideRect && fabRect.x >= sideRect.x + sideRect.width - 2, '1280px 芯助遮挡侧栏工具');
      for (const colorScheme of ['dark', 'light']) {
        await page.emulateMedia({ colorScheme });
        await loc('html[data-theme=' + colorScheme + ']').waitFor();
        for (const width of [320, 1920]) {
          await page.setViewportSize({ width, height: 900 });
          await fab.click();
          await panel.waitFor();
          await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
          const box = await panel.boundingBox();
          assert(box && box.x >= -1 && box.x + box.width <= width + 1, colorScheme + ' ' + width + 'px 芯助越界');
          assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
            colorScheme + ' ' + width + 'px 页面横向溢出');
          await panel.locator('[data-pa="close"]').click();
        }
      }
      await page.setViewportSize({ width: 1280, height: 900 });
      await fab.click();
      await loc('[data-pa-tab="progress"]').click();
      const scope = loc('#pmicAssistScope');
      await scope.selectOption('current');
      const row = panel.locator('[data-run-id="' + runId + '"]:visible');
      assert.equal(await row.count(), 0);
      await scope.selectOption('all');
      const state = await read(), summary = state.crossProjectRuns.find((r) => r.projectId === other && r.runId === runId);
      assert.equal(state.projects.length, 2);
      assert.equal(summary.projectName, '跨项目 Buck 复核');
      assert(['done', 'delivered', 'review', 'approved'].includes(summary.state), summary.state);
      assert(summary.milestoneTitle);
      await row.filter({ hasText: summary.projectName }).filter({ hasText: summary.milestoneTitle }).waitFor();
      await badge.waitFor();
      assert.equal(await badge.innerText(), '1');
      await panel.locator('[data-pa="markAllRead"]').click();
      await badge.waitFor({ state: 'hidden' });

      await loc('[data-pa-tab="chat"]').click();
      const mode = loc('#pmicAssistMode');
      assert.deepEqual(await mode.locator('option').evaluateAll((options) => options.map((o) => o.value).sort()),
        ['chat', 'dispatch', 'note']);
      await mode.selectOption('chat');
      await input.fill('当前项目进度和待办状态是什么？');
      const status = await post('askAssistant', send);
      assert.equal(status.data.reply.source, 'local');
      await panel.getByText('本机直查', { exact: true }).waitFor();
      await input.fill(question);
      const engineering = await post('askAssistant', send);
      assert.equal(engineering.data.reply.source, 'ai');
      assert.equal(engineering.data.reply.text, answer);
      await panel.getByText(answer, { exact: true }).waitFor();
      const saved = await post('capture', panel.locator('[data-pa="saveReplyCard"]'));
      await loc('#toast').filter({ hasText: '待核经验卡' }).waitFor();
      const card = (await read()).cards.find((c) => c.id === saved.data.id);
      assert.deepEqual([card.projectId, card.library, card.state, card.excerpt], [project, 'project', 'draft', answer]);
      await mode.selectOption('note');
      const memo = '下轮补充负载和输入电压条件';
      await input.fill(memo);
      const note = await post('capture', send);
      await loc('#toast').filter({ hasText: '待核随手记' }).waitFor();
      const snapshot = await read(), savedNote = snapshot.cards.find((c) => c.id === note.data.id);
      assert.deepEqual([savedNote.kind, savedNote.state, savedNote.excerpt], ['note', 'draft', memo]);

      // As in composePolling, seed one busy frame. The next automatic poll replaces
      // it with real state on the 1.8 s busy cadence instead of the 12 s idle timer.
      const cursor = '0'.repeat(64);
      const step = { id: 'W-poll', worker: 'design', phase: 'work', state: 'running', coreRefs: [] };
      const busy = { id: 'R-poll', steps: [step], state: 'running', task: '后台更新', flow: 'design', done: 0, reasons: [] };
      await page.route('**/api/core?read=state*', (route) => route.fulfill({
        json: { ...snapshot, runs: [busy], cursor },
      }), { times: 1 });
      await waitForDeskPoll(page);
      const draft = '检查驱动回路版图过孔与 SW 寄生电感';
      await input.fill(draft);
      await Promise.all([
        page.waitForResponse((res) => {
          const url = new URL(res.url());
          return res.status() === 200 && url.pathname === '/api/core' &&
            url.searchParams.get('read') === 'state' && url.searchParams.get('after') === cursor;
        }),
        waitForDeskPoll(page, true),
        page.waitForTimeout(2000),
      ]);
      assert.equal(await input.inputValue(), draft);
      assert(await input.evaluate((el) => el === document.activeElement), '轮询后芯助输入框失焦');
      await mode.selectOption('dispatch');
      await loc('#pmicAssistPreset').selectOption('layout');
      const { sent, data } = await post('dispatch', send);
      assert.equal(sent.spec.projectId, project);
      assert.equal(sent.spec.deliveryTarget, 'analysis');
      assert.deepEqual(sent.spec.workers, ['layout']);
      const deadline = Date.now() + 16000;
      let run;
      do {
        run = (await read()).runs.find((r) => r.id === data.id);
        if (run && run.steps.every((s) => !['queued', 'running', 'waiting', 'blocked'].includes(s.state))) break;
        assert(Date.now() < deadline, '版图专项目标未交付');
        await page.waitForTimeout(150);
      } while (true);
      assert.equal(run.deliveryTarget, 'analysis');
      assert(run.task.includes(draft));
      assert(run.steps.some((s) => s.worker === 'layout'));
      assert(['done', 'delivered', 'review', 'approved'].includes(run.state), run.state);
    }, 'assistant');
    console.log('PASS 左下角芯助悬浮窗：跨项目进度与未读角标、本机直查与模型快问存待核卡、三模直派局部专项与双色 320–1920px 零溢出');

    await withAssistantDesk(async function cadenceCutIn({ loc, post, read, project, home }) {
      const { mkdir, writeFile, readFile } = require('node:fs/promises');
      const root = path.join(home, 'sample'), cds = path.join(root, 'cds.lib');
      const definition = 'DEFINE pmic_lib ./pmic_lib\n';
      for (const [view, file] of [['schematic', 'sch.oa'], ['layout', 'layout.oa']]) {
        const dir = path.join(root, 'pmic_lib', 'buck_core', view);
        await mkdir(dir, { recursive: true });
        await writeFile(path.join(dir, file), '');
      }
      await writeFile(cds, definition);
      const panel = loc('#panel[open] #panelForm'), field = (name) => panel.locator('[name="' + name + '"]');
      await loc('#agentBoard [data-do="openCutIn"]').click();
      await panel.locator('[data-do="openCadenceEnv"]').click();
      await field('mode').selectOption('local');
      await field('localRoot').fill(root);
      await post('testCadenceEnv', panel.locator('[data-do="testCadenceEnv"]'));
      await panel.locator('.pa-check[data-tone="good"]').waitFor();
      const env = (await post('saveCadenceEnv', loc('#confirmAction'))).data.cadenceEnv;
      assert(env.configured && env.mode === 'local' && env.localRoot === root);
      await panel.locator('[name=target][value=new]').check();
      await field('workspacePath').fill(cds);
      const scan = await post('scanCadenceProject', panel.locator('[data-do="scanCadenceProject"]'));
      assert.equal(scan.data.cdsLibPath, cds);
      await field('libSelect').selectOption('pmic_lib');
      await field('cellSelect').selectOption('buck_core');
      assert.equal(await field('lib').inputValue(), 'pmic_lib');
      assert.equal(await field('cell').inputValue(), 'buck_core');
      assert(await panel.locator('[name=preset][value=circuit]').isChecked());
      await panel.getByText('版图寄生专项', { exact: true }).click();
      assert(await panel.locator('[name=preset][value=layout]').isChecked());
      const { data } = await post('quickCutInProject', loc('#confirmAction'));
      assert(data.projectId && data.projectId !== project);
      const flow = loc('#flowMainCanvas #flowForm');
      await flow.waitFor();
      assert.equal(await loc('#project').inputValue(), data.projectId);
      const state = await read(data.projectId), binding = state.projectCadence;
      assert.equal(state.project.id, data.projectId);
      assert.equal(state.projects.length, 2);
      assert.deepEqual([binding.lib, binding.cell, binding.preset], ['pmic_lib', 'buck_core', 'layout']);
      assert.equal(await flow.locator('[name=deliveryTarget]:checked').inputValue(), 'analysis');
      assert.deepEqual(await flow.locator('[name=workers]:checked').evaluateAll((rows) => rows.map((r) => r.value)), ['layout']);
      assert((await flow.locator('[name=task]').inputValue()).includes('pmic_lib/buck_core'));
      assert.equal(await readFile(cds, 'utf8'), definition);
    }, 'cutin');
    console.log('PASS 已有项目局部切入：配置测试本地 Cadence 库、只读扫描 cds.lib 单元并一键创建电路/版图优化专项');
  } finally {
    await browser.close();
  }
})().catch((err) => {
  console.error(err.message);
  process.exitCode = 1;
});
