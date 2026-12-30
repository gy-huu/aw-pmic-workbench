// Run "node tests/drafts.cjs" from the workstation. This test accepts no external
// URL. A test-only process creates a new loopback port, temporary DB and fake AI.
const path = require('node:path');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
let playwright;
try {
  playwright = require('playwright');
} catch {
  playwright = require(path.join(path.dirname(process.execPath), '..', 'node_modules', 'playwright'));
}

const fixture = `
import json, tempfile, threading, time
from pathlib import Path
import server, jobs, test_jobs
with tempfile.TemporaryDirectory(prefix='staff-draft-test-') as tmp:
    d=jobs.Desk(Path(tmp), execute=test_jobs.answer, enabled=True)
    d.action(dict(action='delegate',goal='draft-isolation',scope=['layout','rd_floorplan'],project='draft-test'))
    for _ in range(150):
        d.tick()
        if d.rows.get('W-005',{}).get('state')=='review':break
        time.sleep(.02)
    assert d.rows['W-005']['state']=='review'
    with server.Local(0) as srv:
        srv.desk=d
        scheduler=threading.Thread(target=d.serve,daemon=True)
        service=threading.Thread(target=srv.serve_forever,daemon=True)
        scheduler.start()
        service.start()
        try:
            print(json.dumps([srv.origin, srv.access.issue(), srv.access.issue()]), flush=True)
            input()
        finally:
            d.close()
            srv.shutdown()
            service.join(2)
            scheduler.join(2)
`;
async function run() {
  const py=spawn(process.env.TEST_PYTHON||(process.platform==='win32'?'py':'python3'),['-B','-X','utf8','-c',fixture],{
    cwd:path.resolve(__dirname,'..'),stdio:['pipe','pipe','inherit'],windowsHide:true
  });
  const ended=once(py,'exit');
  const lines=createInterface({input:py.stdout});
  let browser;
  try {
    const [url, ...tickets]=JSON.parse((await lines[Symbol.asyncIterator]().next()).value);
    assert.match(url||'',/^http:\/\/127\.0\.0\.1:\d+$/);
    assert(![18743,18745].includes(Number(new URL(url).port)));
    browser=await playwright.chromium.launch({channel:process.env.BROWSER_CHANNEL||'chrome',headless:true});
    const errors=[];
    async function open(w,h) {
      const page=await browser.newPage({viewport:{width:w,height:h},reducedMotion:'reduce'});
      page.setDefaultTimeout(6500);
      page.on('pageerror',err=>errors.push(err.message));
      await page.goto(url+'/entry#'+tickets.shift(), {waitUntil:'commit'});
      await page.waitForURL(url+'/');
      await page.locator('#jobs .job[data-task=W-005]').click();
      await page.locator('#note').waitFor();
      return page;
    }
    const p=await open(1280,720),q=await open(768,1024);
    const note=p.locator('#note');
    const old='只接收第一版';
    await note.fill(old);
    await note.focus();
    await p.keyboard.press('ArrowLeft');
    const pointer=await note.evaluate(el=>el.selectionStart);
    const send=async(action,text)=>{
      await q.locator('#note').fill(text);
      await q.locator('[data-action='+action+']').click();
      await q.click('#ok');
      await q.locator('#modal').waitFor({state:'hidden'});
    };
    await send('ask','请补充说明');
    await p.waitForFunction(()=>document.querySelector('#paper').innerText.includes('请补充说明'));
    assert.equal(await note.inputValue(),old);
    assert.equal(await p.evaluate(()=>document.activeElement.id),'note');
    assert.equal(await note.evaluate(el=>el.selectionStart),pointer);
    console.log('PASS 同版附加答复保留输入、焦点和插入点');
    await p.locator('[data-action=approve]').click();
    await p.locator('#modal textarea').fill(old+' · 等待复核');
    await q.waitForFunction(()=>document.querySelector('#paper').innerText.includes('请补充说明'));
    await send('return','改成第二版');
    await p.waitForFunction(()=>document.querySelector('#pick option:checked')?.innerText.includes('V2'));
    assert.equal(await note.inputValue(),'');
    await p.click('#ok');
    await p.locator('#modalError').getByText(/更新|版本|变化/).waitFor();
    await p.keyboard.press('Escape');
    await p.locator('[data-action=approve]').click();
    assert.equal(await p.locator('#modal textarea').inputValue(),'');
    await p.keyboard.press('Escape');
    await p.setViewportSize({width:390,height:844});
    await p.locator('.draftRestore summary').click();
    await p.click('#recoverNote');
    assert.equal(await note.inputValue(),old+' · 等待复核');
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    console.log('PASS V1 弹窗不可误签 V2，无自动意见继承，显式核对后允许复制');
    assert.deepEqual(errors,[]);
  } finally {
    lines.close();
    py.stdin.end('\n');
    if(browser)await browser.close();
    const [code]=await ended;
    assert.equal(code,0);
  }
}
run().catch(e=>{console.error(e);process.exitCode=1});
