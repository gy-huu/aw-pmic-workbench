/* Only send this desktop's proof on its own API requests. The independent Cookie is HttpOnly. */
(() => {
  'use strict';
  const storageKey = 'aw-desk.access.v1';
  const browserFetch = window.fetch.bind(window);
  const entry = location.pathname === '/entry';
  const target = () => location.origin + '/entry';
  const proof = () => { try { return localStorage.getItem(storageKey) || ''; } catch { return ''; } };
  if (entry) {
    const grant = location.hash.slice(1);
    history.replaceState(null, '', '/entry');
    if (!grant) return;
    const title = document.getElementById('loginTitle');
    const message = document.getElementById('loginMessage');
    // The shared entry page receives PMIC branding in its title before /core loads.
    const pmic = document.body?.dataset?.edition === 'pmic' || /PMIC/i.test(document.title);
    title.textContent = '正在确认本机登录';
    message.textContent = '正在核对启动凭据。不会调用模型或连接虚拟机。';
    (async () => {
      let reason = '无法连接本机工作台服务或连接超时。请检查托盘中的服务状态，再从桌面图标重新打开。';
      try {
        const r = await browserFetch('/api/session', {method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({ticket:grant}),cache:'no-store',redirect:'error',signal:AbortSignal.timeout(8000)});
        reason = r.status === 401
          ? '启动凭据已过期或已使用。请从桌面图标或系统托盘重新打开工作台，并在 60 秒内进入。'
          : '本机服务未能确认登录。请从系统托盘重新打开工作台。';
        const data = await r.json();
        if (!r.ok || !/^[a-zA-Z0-9_-]{43}$/.test(data.proof)) throw Error();
        reason = '浏览器无法保存本机登录信息。请允许浏览器保存本机站点数据，再从桌面图标重新打开。';
        localStorage.setItem(storageKey,data.proof);
        if (pmic && proof() !== data.proof) throw Error();
        reason = '未能自动打开工作台。请点击下方「已在此浏览器登录，返回工作台」。';
        location.replace('/');
      } catch {
        title.textContent = '需要重新从桌面进入';
        message.textContent = pmic ? reason :
          '启动凭据仅可使用一次，60 秒后失效。请允许浏览器保存本机站点数据，再从启动器重新打开。';
      }
    })();
    return;
  }
  const lock = (credential, expired = false) => {
    if (proof() !== credential) return;
    // Empty proof signals expiry to other tabs. An explicit lock removes the key entirely.
    try {
      if (expired) localStorage.setItem(storageKey, '');
      else localStorage.removeItem(storageKey);
    } catch {}
    window.dispatchEvent(new Event('aw-locked'));
    location.replace(target());
  };
  const renew = () => window.dispatchEvent(new Event('aw-session-renewed'));
  // Keep requests to other origins and static resources untouched.
  window.fetch = async (resource, options) => {
    const url = new URL(resource instanceof Request ? resource.url : resource, location.href);
    if (url.origin!==location.origin || !url.pathname.startsWith('/api/')) return browserFetch(resource,options);
    const credential=proof();
    const headers=new Headers(options?.headers || (resource instanceof Request ? resource.headers : undefined));
    if(credential) headers.set('X-AW-Session',credential);
    const response=await browserFetch(resource,{...options,headers,mode:'same-origin',credentials:'same-origin',redirect:'error'});
    if (response.status===401 && url.pathname!=='/api/lock') {
      const current = proof();
      if (window.__awHasDraft?.()) {
        // A newer login may already have replaced both the cookie and the proof.
        if (current && current!==credential) renew();
        else window.dispatchEvent(new Event('aw-session-expired'));
      } else if (current===credential) lock(credential, true);
      else location.reload();
    }
    return response;
  };
  window.addEventListener('storage',ev=>{
    if (ev.key!==null && ev.key!==storageKey && ev.key!=='aw.desk.proof') return;
    if (ev.newValue) renew();
    else if (!proof()) {
      if (ev.newValue==='' && window.__awHasDraft?.()) window.dispatchEvent(new Event('aw-session-expired'));
      else {
        window.dispatchEvent(new Event('aw-locked'));
        location.replace(target());
      }
    }
  });
  window.addEventListener('pageshow',ev=>{
    if (!ev.persisted) return;
    if (window.__awHasDraft?.()) renew();
    else location.reload();
  });
  document.addEventListener('click',async ev=>{
    if (!ev.target.closest('[data-aw-lock]')) return;
    if (!confirm('锁定本浏览器中的员工台和工程页？未提交的输入会清空，正在执行的作业继续运行。')) return;
    const credential = proof();
    try {
      await fetch('/api/lock',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}',signal:AbortSignal.timeout(5000)});
    } catch {
      // Clear this browser's proof even when the service is unreachable.
    } finally {
      lock(credential);
    }
  });
})();
