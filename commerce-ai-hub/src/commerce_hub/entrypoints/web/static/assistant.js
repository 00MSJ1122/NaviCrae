(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  if (!$('#assistant-form')) return;
  const panel = $('#assistant-panel'), launcher = $('#assistant-launcher'), messages = $('#assistant-messages');
  const composer = $('#assistant-question'), submitButton = $('#assistant-submit');
  const memoryKey = 'hub.assistant.conversation';
  const human = value => window.hubPresentation.readable(value);
  const element = (tag, className, value) => {
    const node = document.createElement(tag); if (className) node.className = className;
    if (value != null) node.textContent = value; return node;
  };
  let generation = 0, controller = null, pending = null, previousId = null, owner = null, busy = false;
  let sourceGeneration = 0, sourceController = null, sourceButton = null;
  const storeNames = {}, analyses = new Map();
  function setOpen(open) {
    panel.hidden = !open; launcher.setAttribute('aria-expanded', String(open));
    document.body.classList.toggle('assistant-is-open', open);
    if (open) composer.focus({preventScroll:true}); else launcher.focus({preventScroll:true});
  }
  function scrollLatest() {
    const body = panel.querySelector('.assistant-body'); requestAnimationFrame(() => { body.scrollTop = body.scrollHeight; });
  }
  function status(value) { $('#assistant-route').textContent = value; }
  function saveMemory() {
    if (owner && previousId) sessionStorage.setItem(memoryKey, JSON.stringify({owner, previousId}));
    else sessionStorage.removeItem(memoryKey);
  }
  function reset() {
    generation++; controller?.abort(); controller = null; pending = null; previousId = null; busy = false;
    sourceGeneration++; sourceController?.abort(); sourceController = null;
    if ($('#source-dialog').open) $('#source-dialog').close();
    for (const root of messages.querySelectorAll('[data-query-list]')) window.hubPagination.clear(root);
    messages.replaceChildren(); analyses.clear(); composer.value = ''; submitButton.disabled = false;
    $('#assistant-welcome').hidden = false; status(''); sessionStorage.removeItem(memoryKey);
    window.cxWorkbench?.invalidate();
  }
  window.hubAssistant = {open:() => setOpen(true), close:() => setOpen(false), clear:reset,
    prefill:value => { setOpen(true); composer.value = value; composer.focus({preventScroll:true}); }};
  launcher.addEventListener('click', () => setOpen(panel.hidden));
  $('#assistant-close').addEventListener('click', () => setOpen(false));
  $('#assistant-new').addEventListener('click', () => { reset(); composer.focus(); });
  window.addEventListener('hub-session-invalid', () => { reset(); owner = null; });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden && !document.querySelector('dialog[open]')) {
      event.preventDefault(); setOpen(false);
    }
  });
  composer.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault(); if (!busy) $('#assistant-form').requestSubmit();
    }
  });
  function bubble(role, value) {
    const article = element('article', 'assistant-message assistant-message-' + role);
    article.append(element('span', 'assistant-message-name', role === 'user' ? '你' : '内部助手'));
    const body = element('div', 'assistant-message-content', value); article.append(body); messages.append(article);
    $('#assistant-welcome').hidden = true; return body;
  }
  function list(root, items, pageSize, label) {
    root.dataset.queryList = 'true'; for (const item of items) root.append(item);
    if (items.length) window.hubPagination.apply(root, {pageSize, label});
  }
  function sourceAllowed(url) {
    return /^(?:\/assistant\/(?:documents|orders)\/evidence\/[A-Za-z0-9_-]+|\/api\/v1\/replenishment\/inventory\/snapshots\/[a-f0-9]{64})$/.test(url || '');
  }
  async function openSource(source, button, context) {
    const serial = ++sourceGeneration; sourceController?.abort(); sourceController = new AbortController(); sourceButton = button;
    $('#source-title').textContent = human(source.title || '业务资料'); $('#source-meta').textContent = '正在核验当前访问权限';
    $('#source-text').textContent = '正在读取资料…'; if (!$('#source-dialog').open) $('#source-dialog').showModal();
    try {
      const response = await fetch(source.url, {credentials:'same-origin', signal:sourceController.signal});
      if (!response.ok) throw new Error('SOURCE_ACCESS_CHANGED');
      const fresh = await response.json(); if (serial !== sourceGeneration || !$('#source-dialog').open) return;
      $('#source-title').textContent = human(fresh.title || source.title || '业务资料');
      $('#source-meta').textContent = [fresh.sourceFilename, fresh.section, fresh.reviewStatus === 'DRAFT' ? '尚未生效' : '已核验访问权限'].filter(Boolean).join(' · ');
      $('#source-text').textContent = window.hubPresentation.source(fresh.text ?? fresh, context);
    } catch (error) {
      if (serial === sourceGeneration && error.name !== 'AbortError') $('#source-text').textContent = window.hubPresentation.error(error.message);
    }
  }
  $('#source-dialog').addEventListener('close', () => {
    sourceGeneration++; sourceController?.abort(); sourceController = null;
    if (sourceButton?.isConnected) sourceButton.focus({preventScroll:true}); sourceButton = null;
  });
  function renderProducts(root, result) {
    const facts = result.facts || {};
    if (!facts.listingKind) return;
    const entries = facts.listingKind === 'catalog' ? facts.products : facts.rows;
    if (!entries?.length) return;
    const section = element('section', 'assistant-products'); section.setAttribute('aria-label', '商品查询结果');
    const items = element('div', 'assistant-product-list'); section.append(items);
    const paging = facts.pagination;
    entries.forEach((product, index) => {
      const item = element('article', 'assistant-product');
      item.append(element('strong', '', ((paging.page - 1) * paging.pageSize + index + 1) + '. ' + (product.productName || '商品名称待补充')));
      item.append(element('div', 'assistant-product-spec', ['货号 ' + product.sku, product.color, product.size].filter(Boolean).join(' · ')));
      if (facts.listingKind === 'inventory') {
        item.append(element('small', '', [storeNames[product.storeId] || product.storeName || product.storeId,
          product.warehouseName || product.warehouseId || '仓库待核实'].filter(Boolean).join(' · ')));
        const metric = key => {
          const value = product.metrics?.[key];
          if (value?.value == null) return '待核实';
          return value.value + ({piece:'件',pieces:'件',quantity:'件',box:'箱',kg:'千克'}[value.unit] || '');
        };
        item.append(element('div', '', '库存 ' + metric('stock') + ' · 可售 ' + metric('available') + ' · 在途 ' + metric('inTransit') + ' · 销量 ' + metric('salesQty')));
      } else if (product.category) item.append(element('small', '', product.category));
      items.append(item);
    });
    const nav = element('nav'); nav.dataset.assistantProductPages = 'true'; section.append(nav);
    window.hubPagination.controls(nav, {page:paging.page, pageSize:paging.pageSize, total:paging.totalRows,
      disabled:false, label:'全部商品分页'}, (page, pageSize) => {
      submit({question:'第 ' + page + ' 页，每页 ' + pageSize + ' 条', previousRequestId:result.requestId});
    });
    root.append(section);
  }
  function setProductPagesBusy(disabled) {
    for (const nav of messages.querySelectorAll('[data-assistant-product-pages]')) {
      for (const control of nav.querySelectorAll('button,select')) {
        if (disabled) { control.dataset.pageWasDisabled = String(control.disabled); control.disabled = true; }
        else if (control.dataset.pageWasDisabled != null) {
          control.disabled = control.dataset.pageWasDisabled === 'true'; delete control.dataset.pageWasDisabled;
        }
      }
    }
  }
  function renderReply(root, result) {
    root.replaceChildren(); root.dataset.requestId = result.requestId;
    const question = result.clarification?.question;
    const answer = question || result.answer || (result.analysisId ? '我正在根据业务资料查询，请稍等。' : '暂未找到足够的信息，可以继续补充问题。');
    root.append(element('div', 'assistant-answer', human(answer)));
    if (result.clarification?.options?.length) {
      const options = element('div', 'assistant-options'); root.append(options);
      const buttons = result.clarification.options.map(option => {
        const product = result.facts?.productCandidates?.find(p => p.sku === option);
        const store = result.facts?.storeCandidates?.find(s => s.id === option);
        const name = product ? [product.productName, product.color, product.size, product.sku].filter(Boolean).join(' · ') : store?.name || storeNames[option] || human(option);
        const button = element('button', 'subtle', name); button.type = 'button';
        button.addEventListener('click', () => { composer.value = product ? product.sku : store?.name || storeNames[option] || option; composer.focus(); });
        return button;
      });
      list(options, buttons, 5, '可选商品或店铺分页');
    }
    renderProducts(root, result);
    if (result.evidence?.length) {
      const details = element('details', 'assistant-sources'); details.append(element('summary', '', '查看回答依据（' + result.evidence.length + '）'));
      const sources = element('div', 'assistant-evidence'); details.append(sources); root.append(details);
      list(sources, result.evidence.map(source => {
        const article = element('article', 'assistant-source');
        const title = human([source.sourceFilename || source.sourceLabel || source.title, source.section,
          source.reviewStatus === 'DRAFT' ? '建议稿，尚未生效' : ''].filter(Boolean).join(' · '));
        if (sourceAllowed(source.url)) {
          const button = element('button', 'subtle assistant-source-link', title || '查看业务依据'); button.type = 'button';
          button.addEventListener('click', () => openSource(source, button, {sku:result.slots?.sku, storeId:source.storeId || result.slots?.storeId, warehouse:result.slots?.warehouse, storeNames})); article.append(button);
        } else article.append(element('p', '', title));
        if (source.capturedAt) article.append(element('small', '', '数据时间 ' + window.hubPresentation.time(source.capturedAt)));
        return article;
      }), 5, '回答依据分页');
    }
    if (result.analysisId) analyses.set(result.analysisId, root);
  }
  window.addEventListener('hub-support-result', event => {
    const view = event.detail.view, root = analyses.get(view.analysisId); if (!root?.isConnected) return;
    event.detail.handled = true; for (const list of root.querySelectorAll('[data-query-list]')) window.hubPagination.clear(list);
    const paragraphs = [view.answer?.summary || view.rulesOnlySummary || view.demoReplaySummary,
      ...(view.answer?.findings || []).map(item => item.text)].filter(Boolean);
    root.replaceChildren(element('div', 'assistant-answer', human(paragraphs.join('\n\n') || '当前资料不足，请继续补充问题背景。')));
    const sources = element('div', 'assistant-evidence'); root.append(sources);
    list(sources, (view.evidenceRefs || []).map(source => window.cxWorkbench.sourceButton(source, view.analysisId)), 5, '回答依据分页');
    scrollLatest();
  });
  window.addEventListener('hub-support-error', event => {
    const root = analyses.get(event.detail.analysisId); if (root?.isConnected) root.append(element('p', 'assistant-error', event.detail.message));
  });
  async function identityOwner(session) {
    const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(session.csrfToken));
    return session.identity.scopeHash + ':' + Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, '0')).join('');
  }
  async function readSession(signal) {
    const response = await fetch('/auth/session', {credentials:'same-origin', signal});
    if (response.status === 401) { reset(); location.replace('/login'); throw new Error('SESSION_EXPIRED'); }
    if (!response.ok) throw new Error('SESSION_CHECK_FAILED'); return response.json();
  }
  async function submit(override = null) {
    const question = (override?.question ?? composer.value).trim(); if (!question || busy) return;
    const parentId = override?.previousRequestId || previousId;
    const body = {question, conversation:true, ...(parentId ? {previousRequestId:parentId} : {})};
    const signature = JSON.stringify(body), serial = generation;
    if (!pending || pending.signature !== signature) pending = {signature, key:crypto.randomUUID(), user:bubble('user', question), reply:bubble('assistant', '')};
    const attempt = pending; busy = true; submitButton.disabled = true; setProductPagesBusy(true); status('正在查询…');
    attempt.reply.replaceChildren(element('p', 'assistant-thinking', '正在理解问题并查询资料…')); scrollLatest();
    controller = new AbortController();
    try {
      const session = await readSession(controller.signal); if (serial !== generation) return;
      const currentOwner = await identityOwner(session); if (serial !== generation) return;
      if (owner && owner !== currentOwner) { reset(); owner = currentOwner; status('登录身份已变化，请重新提问。'); return; }
      owner = currentOwner;
      const response = await fetch('/assistant/ask', {method:'POST', credentials:'same-origin', signal:controller.signal,
        headers:{'Content-Type':'application/json', 'X-CSRF-Token':session.csrfToken, 'Idempotency-Key':attempt.key}, body:signature});
      const result = await response.json(); if (serial !== generation) return;
      if (response.status === 401 || response.status === 403) { reset(); location.replace('/login'); return; }
      if (!response.ok) throw new Error(result.error?.code || 'REQUEST_FAILED');
      previousId = result.requestId; saveMemory(); renderReply(attempt.reply, result); pending = null;
      if (composer.value.trim() === question) composer.value = '';
      status(''); if (result.analysisId) window.cxWorkbench?.openAnalysis(result.analysisId);
      scrollLatest();
    } catch (error) {
      if (serial !== generation || error.name === 'AbortError') return;
      attempt.reply.replaceChildren(element('p', 'assistant-error', window.hubPresentation.error(error.message) + ' 可再次点击发送重试。'));
      if (override) {
        const retry = element('button', 'subtle', '重试翻页'); retry.type = 'button';
        retry.addEventListener('click', () => submit(override)); attempt.reply.append(retry);
      }
      status('查询未完成，请重试。'); scrollLatest();
    } finally { if (serial === generation) { busy = false; submitButton.disabled = false; setProductPagesBusy(false); controller = null; } }
  }
  $('#assistant-form').addEventListener('submit', event => { event.preventDefault(); submit(); });
  let restoring = false;
  const ready = (async () => {
    const serial = generation; restoring = true; busy = true; submitButton.disabled = true;
    try {
      const session = await readSession(); const currentOwner = await identityOwner(session); if (serial !== generation) return;
      owner = currentOwner; const saved = JSON.parse(sessionStorage.getItem(memoryKey) || 'null');
      if (!saved || saved.owner !== owner || !/^[0-7][0-9A-HJKMNP-TV-Z]{25}$/.test(saved.previousId || '')) { sessionStorage.removeItem(memoryKey); return; }
      status('正在恢复会话…');
      const response = await fetch('/assistant/conversations/' + saved.previousId, {credentials:'same-origin'});
      if (serial !== generation) return;
      if (!response.ok) { reset(); status('之前的资料或登录状态已变化，已开始新会话。'); return; }
      const memory = await response.json(); if (serial !== generation) return;
      previousId = saved.previousId;
      for (const turn of memory.turns) { bubble('user', turn.question); renderReply(bubble('assistant', ''), turn.response); }
      const last = memory.turns.at(-1)?.response; if (last?.analysisId) window.cxWorkbench?.openAnalysis(last.analysisId);
      status(''); scrollLatest();
    } catch { if (serial === generation) { sessionStorage.removeItem(memoryKey); status('暂未恢复上次会话，可以直接重新提问。'); } }
    finally { restoring = false; if (serial === generation) { busy = false; submitButton.disabled = false; } }
  })();
  window.addEventListener('hub-route-change', () => { if (!restoring) saveMemory(); });
  fetch('/api/v1/replenishment/inventory/config', {credentials:'same-origin'}).then(r => r.ok ? r.json() : null)
    .then(config => { for (const store of config?.stores || []) storeNames[store.id] = store.name; }).catch(() => {});
  if (new URLSearchParams(location.search).has('assistant') || new URLSearchParams(location.search).has('analysisId') && location.pathname === '/workbench') setOpen(true);
  ready.finally(() => window.dispatchEvent(new Event('hub-assistant-ready')));
})();
