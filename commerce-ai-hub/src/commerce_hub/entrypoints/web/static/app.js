(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  const authChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('cx-session') : null;
  const text = (selector, value) => { const node = $(selector); if (node) node.textContent = value ?? ''; };
  const human = value => window.hubPresentation?.readable(value) || String(value ?? '');
  class ApiFailure extends Error {
    constructor(status, body) { super(body?.error?.code || 'NETWORK_ERROR'); this.status = status; }
  }
  async function api(url, options = {}) {
    const response = await fetch(url, {credentials:'same-origin', ...options,
      headers:{'Content-Type':'application/json', ...(options.headers || {})}});
    let body = null;
    try { body = await response.json(); } catch {}
    if (!response.ok) throw new ApiFailure(response.status, body);
    return body;
  }
  if (document.body.dataset.page === 'login') {
    $('#login-form').addEventListener('submit', async event => {
      event.preventDefault(); const button = $('#login-form button'); button.disabled = true; text('#login-error', '');
      try {
        await api('/auth/login', {method:'POST', body:JSON.stringify({username:$('#username').value, password:$('#password').value})});
        $('#password').value = ''; authChannel?.postMessage({type:'identity-changed'});
        let destination = '/workbench';
        const next = new URLSearchParams(location.search).get('next') || sessionStorage.getItem('hub.replenishmentApprovalReturnTo');
        sessionStorage.removeItem('hub.replenishmentApprovalReturnTo');
        if (next) {
          try {
            const target = new URL(next, location.origin);
            if (target.origin === location.origin && target.pathname === '/workbench/replenishment') destination = target.pathname + target.search;
          } catch {}
        }
        location.assign(destination);
      } catch (error) {
        $('#password').value = '';
        text('#login-error', error.status === 401 ? '用户名或密码不正确。' : '暂时无法登录，请检查连接或输入。');
      } finally { button.disabled = false; }
    });
    return;
  }
  if (document.body.dataset.page !== 'workbench') return;
  const states = {PENDING:'等待查询', RUNNING:'查询中', SUCCEEDED:'已完成', DEGRADED:'待复核', BLOCKED:'资料待补齐', FAILED:'查询未完成'};
  const terminal = new Set(['SUCCEEDED','DEGRADED','BLOCKED','FAILED']);
  let session = null, capabilities = null, analysisId = null, generation = 0, pollTimer = null, controller = null;
  let lastEvidenceButton = null;
  function stop() { clearTimeout(pollTimer); pollTimer = null; controller?.abort(); controller = null; }
  function clearAnalysis() {
    generation++; stop(); analysisId = null;
    window.hubPagination.clear($('#support-result-content'));
    $('#support-result-content').replaceChildren(); $('#support-result').hidden = true;
    sessionStorage.removeItem('cx.lastAnalysisId'); window.hubWorkspace?.setSupportAnalysis(null);
  }
  function invalidateSession() {
    clearAnalysis(); session = null;
    window.dispatchEvent(new Event('hub-session-invalid'));
  }
  function sourceButton(evidence, id) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'subtle assistant-source-link';
    button.textContent = '查看依据：' + human(evidence.title); button.dataset.evidenceId = evidence.evidenceId;
    button.addEventListener('click', () => openSource(id, evidence.evidenceId, button));
    return button;
  }
  function render(view) {
    const detail = {view, handled:false}; window.dispatchEvent(new CustomEvent('hub-support-result', {detail}));
    if (detail.handled) { $('#support-result').hidden = true; return; }
    $('#support-result').hidden = false;
    text('#analysis-status', states[view.state] || '查询结果');
    const root = $('#support-result-content'); window.hubPagination.clear(root); root.replaceChildren();
    const paragraph = document.createElement('p'); paragraph.className = 'assistant-answer';
    paragraph.textContent = human(view.answer?.summary || view.rulesOnlySummary || view.demoReplaySummary || '暂未找到足够资料，请补充问题背景。');
    root.append(paragraph);
    for (const item of view.answer?.findings || []) if (item.text) {
      const p = document.createElement('p'); p.textContent = human(item.text); root.append(p);
    }
    const sources = document.createElement('div'); root.append(sources);
    for (const evidence of view.evidenceRefs || []) sources.append(sourceButton(evidence, view.analysisId));
    if (sources.children.length) window.hubPagination.apply(sources, {pageSize:5, label:'查询依据分页'});
  }
  function error(error) {
    if (error.name === 'AbortError') return;
    if (error.status === 401 || error.status === 403) { invalidateSession(); location.replace('/login'); return; }
    $('#support-result').hidden = false;
    text('#error-banner', window.hubPresentation.error(error.message)); $('#error-banner').hidden = false;
    $('#retry-query').hidden = !analysisId;
    window.dispatchEvent(new CustomEvent('hub-support-error', {detail:{analysisId, message:window.hubPresentation.error(error.message)}}));
  }
  async function poll() {
    if (!analysisId) return;
    const serial = generation, id = analysisId; controller = new AbortController();
    try {
      const progress = await api('/analyses/' + encodeURIComponent(id), {signal:controller.signal});
      if (serial !== generation) return;
      text('#analysis-status', states[progress.state] || '查询中');
      if (terminal.has(progress.state)) {
        const view = await api('/analyses/' + encodeURIComponent(id) + '/result', {signal:controller.signal});
        if (serial !== generation) return;
        render(view); $('#retry-query').hidden = true;
        window.dispatchEvent(new Event('hub-business-changed')); return;
      }
      pollTimer = setTimeout(poll, document.hidden ? 3000 : 1000);
    } catch (caught) { if (serial === generation) error(caught); }
  }
  function adopt(id) {
    clearAnalysis(); analysisId = id; sessionStorage.setItem('cx.lastAnalysisId', id);
    window.hubWorkspace?.setSupportAnalysis(id); text('#analysis-status', '正在查询…');
    $('#error-banner').hidden = true; $('#retry-query').hidden = true;
    window.hubAssistant?.open(); poll();
  }
  async function openSource(id, evidenceId, button) {
    lastEvidenceButton = button; const serial = generation;
    text('#source-title', '业务依据'); text('#source-meta', '正在核验当前访问权限'); text('#source-text', '正在读取…');
    if (!$('#source-dialog').open) $('#source-dialog').showModal();
    try {
      const source = await api('/analyses/' + encodeURIComponent(id) + '/evidence/' + encodeURIComponent(evidenceId));
      if (serial !== generation || !$('#source-dialog').open) return;
      text('#source-title', human(source.title)); text('#source-meta', '业务资料原文');
      text('#source-text', window.hubPresentation.source(source.text));
    } catch (caught) { if (serial === generation) text('#source-text', window.hubPresentation.error(caught.message)); }
  }
  $('#close-source').addEventListener('click', () => $('#source-dialog').close());
  $('#source-dialog').addEventListener('close', () => { if (lastEvidenceButton?.isConnected) lastEvidenceButton.focus(); });
  $('#retry-query').addEventListener('click', () => { $('#error-banner').hidden = true; stop(); poll(); });
  $('#logout').addEventListener('click', async () => {
    const csrf = session?.csrfToken; invalidateSession();
    try { await api('/auth/logout', {method:'POST', headers:{'X-CSRF-Token':csrf || ''}, body:'{}'}); }
    finally { authChannel?.postMessage({type:'logged-out'}); location.replace('/login'); }
  });
  authChannel?.addEventListener('message', () => { invalidateSession(); location.replace('/login'); });
  let checking = false;
  async function checkSession() {
    if (!session || checking) return; checking = true;
    try {
      const current = await api('/auth/session');
      if (current.csrfToken !== session.csrfToken || current.identity.scopeHash !== session.identity.scopeHash) {
        invalidateSession(); location.replace('/login'); return;
      }
      const fresh = await api('/health/capabilities');
      if (capabilities && ['providerMode','sourceMode','capabilityReleaseId'].some(k => fresh[k] !== capabilities[k])) {
        invalidateSession(); location.replace('/workbench');
      }
    } catch (caught) { if (caught.status === 401 || caught.status === 403) error(caught); }
    finally { checking = false; }
  }
  window.addEventListener('focus', checkSession);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkSession(); });
  setInterval(checkSession, 15000);
  window.cxWorkbench = {
    openAnalysis:(id) => adopt(id), invalidate:clearAnalysis,
    startIntent:intent => window.hubAssistant?.prefill({RETURN_GUIDANCE:'我想了解订单的退货条件', COMPLIANCE_CHECK:'我想核查商品的合规要求'}[intent] || '我想查询商品使用与保养方法'),
    sourceButton,
  };
  (async () => {
    try {
      session = await api('/auth/session'); text('#actor-label', human(session.identity.actorId));
      capabilities = await api('/health/capabilities');
      const id = new URLSearchParams(location.search).get('analysisId');
      if (id && /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(id)) adopt(id);
    } catch (caught) { error(caught); }
    window.dispatchEvent(new Event('hub-support-ready'));
  })();
})();
