// node tests/calc.cjs — fully intercepted synthetic page. No live service, account or model.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
let chromium;
try {
  ({chromium} = require('playwright'));
} catch {
  ({chromium} = require(path.join(path.dirname(process.execPath),'..','node_modules','playwright')));
}
const root=path.resolve(__dirname,'..');
const token='test-only-not-a-credential';
const synthetic = `<!doctype html><html lang="zh-CN"><head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <link rel="stylesheet" href="/ui.css"><link rel="stylesheet" href="/calc.css">
  <script>let S={enabled:false,token:'${token}'},offline=true;
    window.submits=0;window.inputs=0;</script>
  <script defer src="/calc.js"></script></head><body data-page="home">
  <form id="order"><button type="button" id="calcOpen">本机复算</button>
    <textarea id="goal" maxlength="12000">已有目标</textarea></form>
  <div id="paper">合成详情</div>
  <script>
    document.querySelector('#order').addEventListener('submit',e=>{e.preventDefault();submits++;});
    document.querySelector('#order').addEventListener('input',e=>{if(e.target.id==='goal')inputs++;});
  </script></body></html>`;
const fixture = [
  {label:'小数相加',expression:'0.1 + 0.2',claimed:'0.3',tolerance:'0',unit:'V'},
  {label:'偏差检查',expression:'(2+3) × 4',claimed:'19.7',tolerance:'0.02',unit:'mA'},
  {label:'非法算式',expression:'1/0',claimed:'0',tolerance:'0',unit:''}
];
function verify(data) {
  const code = "import sys,json;sys.path.insert(0,'.');from calc_verify import verify_rows;print(json.dumps({'rows':verify_rows(json.load(sys.stdin)['rows'])}))";
  return execFileSync(process.env.TEST_PYTHON||(process.platform==='win32'?'py':'python3'),
    ['-I','-S','-B','-X','utf8','-c',code],{cwd:root,windowsHide:true,
      input:JSON.stringify(data),encoding:'utf8',timeout:8000});
}
async function run(){
  // Even the fully intercepted origin uses a disposable OS-selected port.
  const origin=await new Promise((resolve,reject)=>{
    const probe=require('node:net').createServer();
    probe.on('error',reject).listen(0,'127.0.0.1',()=>{
      const {port}=probe.address();
      probe.close(()=>resolve('http://127.0.0.1:'+port));
    });
  });
  const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||'chrome',headless:true,
    args:['--disable-background-networking','--disable-sync','--no-first-run']});
  const errors=[],calls=[];
  let failure='',hold=null;
  try {
    const p=await browser.newPage({offline:true,serviceWorkers:'block',viewport:{width:1360,height:810}});
    p.setDefaultTimeout(5000);
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',async route=>{
      const request=route.request(),url=new URL(request.url());
      try{
        assert.equal(url.origin,origin);
        if(url.pathname==='/')return route.fulfill({contentType:'text/html; charset=utf-8',body:synthetic});
        if(['/calc.css','/calc.js','/ui.css'].includes(url.pathname))
          return route.fulfill({path:path.join(root,url.pathname.slice(1))});
        if(url.pathname==='/favicon.ico')return route.fulfill({status:204});
        assert.equal(url.pathname,'/api/recompute');
        assert.equal(request.method(),'POST');
        assert.equal(request.headers()['x-aw-token'],token);
        assert.equal(request.headers()['content-type'],'application/json');
        const data=request.postDataJSON();
        assert.deepEqual(Object.keys(data),['rows']);
        calls.push(data);
        const block=hold;
        if(block){block.entered();await block.wait;}
        if(failure==='400')return route.fulfill({status:400,json:{error:'合成请求未通过'}});
        if(failure==='wrong')return route.fulfill({json:{rows:[]}});
        if(failure==='html')return route.fulfill({contentType:'text/html',body:'bad reply'});
        return route.fulfill({contentType:'application/json',body:verify(data)});
      }catch(err){errors.push(err.message);await route.abort();}
    });
    const l=s=>p.locator(s), click=s=>l(s).click();
    const change=off=>p.evaluate(value=>{offline=value;dispatchEvent(new Event('desk-connection'));},off);
    const row=(n,field)=>l('#acRows .ac-row').nth(n).locator('[name='+field+']');
    const filled=async()=>{await l('#acRows [data-status]').first().waitFor();};
    const open=items=>p.evaluate(r=>window.openAwCalc(r),items);
    const paste=async txt=>{
      if(!await l('#acImporter').isVisible())await click('#acPaste');
      await l('#acSource').fill(txt);
      await click('#acImport');
    };
    const checkWidth=async()=>assert(await p.evaluate(()=>{
      const d=document.getElementById('awCalc');
      return d.scrollWidth<=d.clientWidth+1 && d.getBoundingClientRect().width<=innerWidth &&
        [...d.querySelectorAll('.ac-scroll,.ac-row,.ac-frame,#acReview')].every(n=>n.scrollWidth<=n.clientWidth+1);
    }),'unexpected horizontal overflow');
    await p.goto(origin);
    assert(await l('#calcOpen').isDisabled());
    assert.equal(await open(fixture),false);
    await change(false);
    assert(await l('#calcOpen').isEnabled());
    await click('#calcOpen');
    await l('#awCalc').waitFor();
    assert.equal(calls.length,0);
    await click('#acRun');
    assert.match(await l('#acError').innerText(),/先填写/);
    await row(0,'label').fill('电压');
    await row(0,'expression').fill('0.1+0.2');
    await row(0,'claimed').fill('0.3');
    await row(0,'tolerance').fill('0');
    await row(0,'unit').fill('V');
    await click('#acAdd');assert.equal(await l('.ac-row').count(),2);
    await l('.ac-remove').last().click();assert.equal(await l('.ac-row').count(),1);
    await click('#acRun');await filled();
    assert.match(await l('.ac-computed').innerText(),/0\.3 V/);
    assert.equal(await l('#acRows .ac-row').first().getAttribute('data-status'),'pass');
    await row(0,'claimed').fill('0.4');
    assert.equal(await l('.ac-computed').count(),0);
    assert(await l('#acPreview').isDisabled());
    await click('#acClose');
    console.log('PASS offline guard, enabled=false, manual editing, add/delete and invalidation');

    const tsv='名称\t表达式\t声称值\t单位\t绝对容差\r\n'+fixture.map(
      r=>[r.label,r.expression,r.claimed,r.unit,r.tolerance].join('\t')).join('\r\n');
    await click('#calcOpen');await paste(tsv);
    assert.equal(await l('.ac-row').count(),3);
    await click('#acRun');await filled();
    assert.deepEqual(calls.at(-1).rows,fixture);
    assert.deepEqual(await l('.ac-row').evaluateAll(nodes=>nodes.map(n=>n.dataset.status)),['pass','mismatch','invalid']);
    assert.match(await l('.ac-reason').nth(1).textContent(),/0\.3/);
    assert.match(await l('.ac-reason').last().textContent(),/零/);
    assert.equal(await l('#acRows input[type=checkbox]').count(),2);
    await checkWidth();
    if(process.env.CALC_TEST_PREVIEW==='desktop') console.log('SHOT '+(await p.screenshot()).toString('base64'));
    await click('#acSelect');await click('#acPreview');
    assert.match(await l('#acText').textContent(),/超差/);
    assert.doesNotMatch(await l('#acText').textContent(),/非法算式/);
    await p.keyboard.press('Escape');
    assert.equal(await l('#goal').inputValue(),'已有目标');
    await click('#acPreview');
    await l('#goal').evaluate(e=>e.value='外部改过的目标');
    await click('#acConfirm');
    assert.match(await l('#acReviewError').innerText(),/已变化/);
    assert.equal(await l('#goal').inputValue(),'外部改过的目标');
    await click('#acBack');
    await l('#goal').evaluate(e=>e.maxLength=20);
    await click('#acPreview');assert(await l('#acConfirm').isDisabled());
    await click('#acBack');await l('#goal').evaluate(e=>e.maxLength=12000);
    await l('#acRows input[type=checkbox]').first().uncheck();
    await click('#acPreview');await click('#acConfirm');
    const goal=await l('#goal').inputValue();
    assert(goal.startsWith('外部改过的目标\n\n'));
    assert(goal.includes('超差')&&!goal.includes('小数相加')&&!goal.includes('非法算式'));
    assert.deepEqual(await p.evaluate(()=>[inputs,submits]),[1,0]);
    console.log('PASS TSV header mapping, exact gap, status selection, preview/cancel, maxlength, append-only input');

    await p.evaluate(()=>document.body.dataset.page='detail');
    const count=calls.length;
    assert.equal(await open(fixture),true);
    assert.equal(calls.length,count);
    await paste('a\t(8-3)\t5\t0\tA');
    assert.equal(await l('.ac-row').count(),4);
    await paste('损坏\t3');
    assert.match(await l('#acImportError').innerText(),/5 列/);
    assert.equal(await l('.ac-row').count(),4);
    await paste('bad\t1\t1\t0\tV\n'.repeat(129));
    assert.match(await l('#acImportError').innerText(),/128/);
    await click('#acCancelPaste');await click('#acClose');
    await click('#calcOpen');
    const inert='<img src=x onerror="window.changed=true">';
    await paste(JSON.stringify({rows:[{...fixture[0],label:inert,expression:'2^(-3)',claimed:0.125}]}));
    await click('#acRun');await filled();
    assert.equal(await l('#awCalc img').count(),0);
    assert.equal(await row(0,'label').inputValue(),inert);
    assert.equal(await p.evaluate(()=>window.changed),undefined);
    await p.setViewportSize({width:390,height:844});await checkWidth();
    if(process.env.CALC_TEST_PREVIEW==='mobile') console.log('SHOT '+(await p.screenshot()).toString('base64'));
    await p.setViewportSize({width:320,height:720});await checkWidth();
    await p.setViewportSize({width:1360,height:810});
    console.log('PASS detail prefill, atomic paste rejection, JSON, inert labels, narrow screens');

    for (const [kind,expected] of [['400',/合成请求/],['wrong',/不符/],['html',/异常/]]) {
      failure=kind;
      await click('#acRun');
      await p.waitForFunction(()=>document.querySelector('#acError').textContent.length>0);
      assert.match(await l('#acError').textContent(),expected);
      assert(await l('#acPreview').isDisabled());
    }
    failure='';
    let entered,done;
    const started=new Promise(resolve=>entered=resolve);
    hold={entered,wait:new Promise(resolve=>done=resolve)};
    await click('#acRun');await started;
    await row(0,'expression').fill('1 / 8');
    done();hold=null;
    await p.waitForTimeout(150);
    assert.equal(await l('.ac-computed').count(),0);
    await click('#acRun');await filled();
    await click('#acSelect');await click('#acPreview');await change(true);
    assert(await l('#acRun').isDisabled());
    assert(await l('#acConfirm').isHidden());
    assert.equal(await l('#goal').inputValue(),goal);
    await change(false);
    assert.equal(await l('.ac-computed').count(),0);
    assert(await l('#acPreview').isDisabled());
    await click('#acClose');
    const many=Array.from({length:128},(_,i)=>({...fixture[0],label:'批次行 '+(i+1)}));
    await open(many);
    assert(await l('#acAdd').isDisabled());
    await paste('多出一行\t2\t2\t0\tV');
    assert.match(await l('#acImportError').innerText(),/128/);
    assert.equal(await l('.ac-row').count(),128);
    await click('#acCancelPaste');await click('#acRun');await filled();
    assert.equal(await l('.ac-row[data-status=pass]').count(),128);
    await click('#acSelect');await click('#acPreview');
    assert(await l('#acConfirm').isDisabled());
    assert.match(await l('#acReviewError').innerText(),/超出/);
    await click('#acBack');await click('#acClose');
    await open(JSON.stringify([{...fixture[0],claimed:'0.300000000000000000000000000000000001'}]));
    assert.equal(await row(0,'claimed').inputValue(),'0.300000000000000000000000000000000001');
    await click('#acRun');await filled();
    assert.equal(await l('#acRows .ac-row').first().getAttribute('data-status'),'mismatch');
    await click('#acSelect');await click('#acPreview');
    await p.evaluate(()=>{S.token='second-test-token';});
    await click('#acConfirm');
    assert.equal(await l('#goal').inputValue(),goal);
    assert.match(await l('#acError').textContent(),/变化/);
    await click('#acClose');
    assert.deepEqual(await p.evaluate(()=>[inputs,submits]),[1,0]);
    assert.deepEqual(errors,[]);
    console.log('PASS 128-row batch, rejected overflow, exact digits and changed session');
    console.log('PASS 400, malformed reply, stale request, disconnect/reconnect; no dispatch, no external I/O');
  } finally {await browser.close();}
}
run().catch(err=>{console.error(err);process.exitCode=1;});
