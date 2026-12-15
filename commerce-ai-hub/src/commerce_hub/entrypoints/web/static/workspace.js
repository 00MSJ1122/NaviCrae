(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  const panels = [...document.querySelectorAll('[data-agent-panel]')];
  if (!panels.length) return;
  const labels = {finance:'利润贡献', advertising:'广告经营',overview:'工作台概览', inventory:'补货工作台', support:'内部助手', data:'数据补录中心', analysis:'补货分析与审批', supply:'供应运营分析', service:'履约与售后分析', forms:'仓储物流业务', knowledge:'业务知识库', reviews:'商品评论分析'};
  const remembered = {finance:'/workbench/finance', advertising:'/workbench/advertising',overview:'/workbench?view=overview', inventory:'/workbench/replenishment', support:'/workbench', data:'/workbench/replenishment?view=data', analysis:'/workbench/replenishment?view=sku', supply:'/workbench/operations?agent=supply', service:'/workbench/operations?agent=service', forms:'/workbench/business-forms', knowledge:'/workbench/knowledge', reviews:'/workbench/product-reviews'};
  let lastReplenishment = remembered.inventory;
  let tabs = ['overview', 'inventory', 'data'];
  let overview = null, overviewBusy = false, overviewGeneration = 0, pendingIntent = null, pendingAnalysis = null;
  let agentFilter = 'all', page = 1;
  const attention = item => ['BLOCKED','FAILED','DEGRADED'].includes(item.analysisState);
  const running = item => ['RUNNING','PENDING'].includes(item.analysisState);
  const states = {PENDING:'等待执行',RUNNING:'分析中',SUCCEEDED:'成功完成',DEGRADED:'待人工复核',BLOCKED:'请先补齐资料',FAILED:'分析失败',CANCELLED:'已取消',PENDING_APPROVAL:'待审批',APPROVED:'已审批',EXECUTING:'提交中',EXECUTED:'已提交 ERP'};
  const el = (tag, className, value) => {const node = document.createElement(tag); if(className) node.className = className; if(value != null) node.textContent = value; return node;};
  const formatTime = value => {const d = new Date(value); return Number.isNaN(d.getTime()) ? '—' : new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(d);};
  const sameWorkspace = url => url.origin === location.origin && ['/workbench','/workbench/replenishment','/workbench/operations','/workbench/business-forms','/workbench/knowledge','/workbench/product-reviews','/workbench/finance','/workbench/advertising'].includes(url.pathname);
  function routeKey(url = new URL(location.href)) {
    if(url.pathname === '/workbench/finance') return 'finance';
    if(url.pathname === '/workbench/advertising') return 'advertising';
    if(url.pathname === '/workbench/operations') return url.searchParams.get('agent') === 'supply' ? 'supply' : 'service';
    if(url.pathname === '/workbench/business-forms') return 'forms';
    if(url.pathname === '/workbench/knowledge') return 'knowledge';
    if(url.pathname === '/workbench/product-reviews') return 'reviews';
    if(url.pathname === '/workbench') return url.searchParams.has('analysisId')||url.searchParams.has('assistant') ? 'support' : 'overview';
    return url.searchParams.get('view') === 'data' ? 'data' : url.searchParams.get('view') === 'sku' || url.searchParams.has('sku') || url.searchParams.has('analysisId') || url.searchParams.has('proposalId') ? 'analysis' : 'inventory';
  }
  function remember() {const key = routeKey(); remembered[key] = location.pathname + location.search + location.hash; if(['inventory','analysis','data'].includes(key)) lastReplenishment = remembered[key];}
  function renderTabs() {
    const key = routeKey();
    $('#hub-page-tabs').replaceChildren(...tabs.map(tab => {
      const wrapper = el('span','hub-page-tab' + (tab === (key==='support'?'overview':key) ? ' is-active' : ''));
      const button = el('button','',labels[tab]); button.type = 'button'; button.dataset.tabRoute = tab;
      if(tab === key) button.setAttribute('aria-current','page'); wrapper.append(button);
      if(tab !== 'overview') {const close = el('button','hub-tab-close','×'); close.type = 'button'; close.dataset.closeTab = tab; close.setAttribute('aria-label','关闭' + labels[tab] + '页签'); wrapper.append(close);}
      return wrapper;
    }));
  }
  function activate() {
    const key = routeKey(), agent = ['overview','support'].includes(key) ? 'overview' : ['supply','service'].includes(key) ? 'operations' : ['forms','knowledge','reviews','finance','advertising'].includes(key) ? key : 'replenishment';
    document.body.dataset.agent = agent;
    for(const panel of panels) panel.hidden = panel.dataset.agentPanel !== agent;
    if(key!=='support'&&!tabs.includes(key)) tabs.push(key);
    for(const link of document.querySelectorAll('[data-nav]')) {const selected = link.dataset.nav === (['data','supply','service','forms','knowledge','reviews','finance','advertising'].includes(key) ? key : agent); link.classList.toggle('is-active',selected); if(selected) link.setAttribute('aria-current','page'); else link.removeAttribute('aria-current');}
    for(const link of document.querySelectorAll('[data-subnav]')) link.classList.toggle('is-active',link.dataset.subnav === key);
    $('#hub-active-label').textContent = labels[key]; document.title = labels[key] + ' · 远帆业务工作空间'; renderTabs();
    document.body.classList.toggle('hub-performance', ['finance','advertising'].includes(key));
    window.dispatchEvent(new CustomEvent('hub-route-change',{detail:{agent,view:key}})); if(key === 'overview'||key==='support') loadOverview(); if(key==='support'&&(new URL(location.href).searchParams.has('analysisId')||new URL(location.href).searchParams.has('assistant'))) window.hubAssistant?.open();
  }
  function navigate(href, options = {}) {
    const target = new URL(href,location.href); if(!sameWorkspace(target)) {location.assign(target.href); return;}
    remember(); if(options.replace) history.replaceState(null,'',target.pathname + target.search + target.hash); else if(target.href !== location.href) history.pushState(null,'',target.pathname + target.search + target.hash);
    remember(); activate(); if(options.focus) $('#hub-content').focus({preventScroll:true});
  }
  window.hubWorkspace = {navigate, setSupportAnalysis(id) {const target = new URL(remembered.support,location.origin); target.searchParams.delete('view'); target.searchParams.delete('analysisId'); if(id) target.searchParams.set('analysisId',id); remembered.support = target.pathname + target.search; if(routeKey()==='support') history.replaceState(null,'',remembered.support);}, showSupport() {window.hubAssistant?.open();}};
  function applySupportRequest() {
    if(!window.cxWorkbench) return;
    if(pendingAnalysis) {const id = pendingAnalysis; pendingAnalysis = null; window.cxWorkbench.openAnalysis(id);}
    if(pendingIntent) {const intent = pendingIntent; pendingIntent = null; window.cxWorkbench.startIntent?.(intent);}
  }
  function openRecord(id) {
    const item = overview?.items.find(row => row.id === id); if(!item) return;
    if(item.agent === 'support') {pendingAnalysis = id; navigate('/workbench?analysisId=' + encodeURIComponent(id)); applySupportRequest();}
    else if(['finance','advertising'].includes(item.agent)) navigate('/workbench/'+item.agent+'?analysisId='+encodeURIComponent(id),{focus:true});
    else {const target = new URL('/workbench/replenishment?view=sku',location.origin); target.searchParams.set('analysisId',id); if(item.proposalId) target.searchParams.set('proposalId',item.proposalId); navigate(target.href,{focus:true});}
  }
  function matchesStatus(item, status) {return !status || (status === 'running' && running(item)) || (status === 'attention' && attention(item)) || (status === 'pending' && item.state === 'PENDING_APPROVAL') || (status === 'completed' && item.analysisState === 'SUCCEEDED');}
  function filteredItems() {
    const keyword = $('#hub-record-search').value.trim().toLocaleLowerCase(), store = $('#hub-record-store').value, status = $('#hub-record-status').value;
    return (overview?.items || []).filter(item => (agentFilter === 'all' || (agentFilter === 'attention' ? attention(item) : item.agent === agentFilter)) && (!store || item.storeIds.includes(store)) && matchesStatus(item,status) && (!keyword || [item.id,item.title,item.objectId,...item.storeIds,...Object.values(item.storeNames||{})].join(' ').toLocaleLowerCase().includes(keyword)));
  }
  function statusClass(item) {return item.state === 'PENDING_APPROVAL' ? 'amber' : attention(item) ? 'danger' : running(item) ? 'blue' : 'teal';}
  function renderRecords() {
    if(!overview) return;
    const items = filteredItems(), size = Number($('#hub-page-size').value), maxPage = Math.max(1,Math.ceil(items.length / size)); page = Math.min(page,maxPage);
    const rows = items.slice((page - 1) * size,page * size).map((item,index) => {
      const tr = el('tr'); tr.append(el('td','hub-row-no',(page - 1) * size + index + 1),el('td','hub-record-time',formatTime(item.createdAt)));
      const title = el('td','hub-record-title-cell'); title.append(el('strong','',window.hubPresentation.readable(item.title)),el('small','',[item.warehouseName,item.sourceMode === 'fixture' ? '演示资料' : 'ERP 业务数据'].filter(Boolean).join(' · ')));
      const type = el('td'); type.append(el('span','hub-type ' + (item.agent === 'support' ? 'teal' : 'blue'),({support:'客服分析',replenishment:'补货分析',finance:'利润贡献',advertising:'广告经营'})[item.agent] || item.agent));
      const state = el('td'); state.append(el('span','hub-status ' + statusClass(item),states[item.state] || '待处理'));
      const actions = el('td'), button = el('button','hub-inline-action','查看'); button.type = 'button'; button.dataset.openRecord = item.id; button.setAttribute('aria-label','查看记录 ' + item.title); actions.append(button);
      tr.append(title,type,el('td','hub-record-object',item.objectId || '—'),el('td','hub-record-store-cell',item.storeIds.map(id=>item.storeNames?.[id]||'当前授权店铺').join('、') || '—'),state,actions); return tr;
    });
    if(!rows.length) {const tr = el('tr'), td = el('td','hub-table-empty','当前范围没有匹配记录，可从常用功能开始处理业务。'); td.colSpan = 8; tr.append(td); rows.push(tr);}
    $('#hub-record-rows').replaceChildren(...rows); $('#hub-record-count').textContent = overview.items.length; $('#hub-filter-summary').textContent = '匹配 ' + items.length + ' 条';
    $('#hub-page-summary').textContent = '共 ' + items.length + ' 条记录' + (items.length ? '，显示 ' + ((page - 1) * size + 1) + '–' + Math.min(page * size,items.length) + ' 条' : '');
    $('#hub-page-number').textContent = page + ' / ' + maxPage; $('#hub-prev-page').disabled = page <= 1; $('#hub-next-page').disabled = page >= maxPage;
    for(const button of document.querySelectorAll('[data-record-agent]')) {const active = button.dataset.recordAgent === agentFilter; button.classList.toggle('is-active',active); button.setAttribute('aria-pressed',String(active));}
    for(const metric of document.querySelectorAll('[data-metric]')) {const key = metric.dataset.metric, active = (agentFilter === key && !$('#hub-record-status').value) || (['running','pending','completed'].includes(key) && $('#hub-record-status').value === key) || (key === 'attention' && agentFilter === 'attention'); metric.classList.toggle('is-active',active); metric.setAttribute('aria-pressed',String(active));}
  }
  function renderOverview() {
    for(const node of document.querySelectorAll('[data-count]')) node.textContent = overview.metrics[node.dataset.count].toLocaleString('zh-CN');
    for(const node of document.querySelectorAll('[data-side-count]')) {node.textContent = overview.metrics[node.dataset.sideCount]; node.hidden = false;}
    for(const node of document.querySelectorAll('[data-filter-count]')) node.textContent = node.dataset.filterCount === 'all' ? overview.items.length : overview.metrics[node.dataset.filterCount];
    const store = $('#hub-record-store'), selectedStore = store.value; store.replaceChildren(new Option('全部店铺',''),...[...new Set(overview.items.flatMap(item => item.storeIds))].sort().map(id => new Option(overview.items.find(item=>item.storeNames?.[id])?.storeNames[id]||'当前授权店铺',id))); store.value = selectedStore;
    $('#hub-overview-time').textContent = '更新于 ' + formatTime(overview.updatedAt);
    window.hubSnapshots?.render();
    const activities = [...overview.items].sort((a,b) => b.updatedAt.localeCompare(a.updatedAt)).slice(0,2).map(item => {
      const button = el('button','hub-activity'); button.type = 'button'; button.dataset.openRecord = item.id;
      const heading = el('span','hub-activity-heading'); heading.append(el('span','hub-activity-dot'),el('strong','',(({support:'客服分析',replenishment:'补货分析',finance:'利润贡献',advertising:'广告经营'})[item.agent] || item.agent)+'更新'),el('span','hub-status ' + statusClass(item),states[item.state] || item.state),el('time','',formatTime(item.updatedAt)));
      const body = el('span','hub-activity-body'); body.append(el('small','',item.storeIds.map(id=>item.storeNames?.[id]||'当前授权店铺').join('、') || '当前授权资料'),el('span','',window.hubPresentation.readable(item.title))); button.append(heading,body); return button;
    });
    $('#hub-activity-list').replaceChildren(...(activities.length ? activities : [el('p','hub-activity-empty','当前账号暂无可访问的分析动态。')])); renderRecords();
  }
  async function loadOverview(force = false) {
    if(overviewBusy || (!force && overview && Date.now() - overview.loadedAt < 15000)) return;
    const serial = ++overviewGeneration; overviewBusy = true; $('#hub-overview-error').hidden = true;
    try {
      const response = await fetch('/api/v1/workspace/overview',{credentials:'same-origin',cache:'no-store'});
      if(!response.ok) {if(response.status === 401 || response.status === 403) {window.dispatchEvent(new Event('hub-session-invalid')); location.replace('/login'); return;} throw new Error('读取记录失败');}
      const body = await response.json(); if(serial !== overviewGeneration) return; overview = {...body,loadedAt:Date.now()}; renderOverview();
    } catch(error) {
      if(serial !== overviewGeneration) return;
      $('#hub-overview-error').textContent = '暂时无法读取业务记录，请检查连接后刷新。'; $('#hub-overview-error').hidden = false; $('#hub-overview-time').textContent = overview ? '当前显示上次读取的记录' : '尚未读取记录';
      if(!overview) {const tr = el('tr'), td = el('td','hub-table-empty','记录暂不可用，请刷新重试。'); td.colSpan = 8; tr.append(td); $('#hub-record-rows').replaceChildren(tr);}
    } finally {if(serial === overviewGeneration) {overviewBusy = false; window.hubSnapshots?.render();}}
  }
  document.addEventListener('click',event => {
    const close = event.target.closest('[data-close-tab]'); if(close) {const key = close.dataset.closeTab,index = tabs.indexOf(key); tabs = tabs.filter(tab => tab !== key); if(routeKey() === key) navigate(remembered[tabs[Math.max(0,index - 1)] || 'overview']); else renderTabs(); return;}
    const tab = event.target.closest('[data-tab-route]'); if(tab) {navigate(remembered[tab.dataset.tabRoute]); return;}
    const record = event.target.closest('[data-open-record]'); if(record) {openRecord(record.dataset.openRecord); return;}
    const filter = event.target.closest('[data-record-agent]'); if(filter) {agentFilter = filter.dataset.recordAgent; page = 1; $('#hub-record-status').value = ''; renderRecords(); return;}
    const metric = event.target.closest('[data-metric]'); if(metric) {const key = metric.dataset.metric; agentFilter = ['replenishment','support','attention'].includes(key) ? key : 'all'; $('#hub-record-status').value = ['running','pending','completed'].includes(key) ? key : ''; page = 1; renderRecords(); return;}
    if(event.target.closest('[data-hub-assistant]')) {if($('#assistant-panel').hidden) $('#assistant-launcher').click(); else $('#assistant-question').focus(); return;}
    const action = event.target.closest('[data-hub-route]'); if(action) {if(action.dataset.hubIntent){window.hubAssistant?.open();window.hubAssistant?.prefill(action.dataset.hubIntent==='RETURN_GUIDANCE'?'我想了解订单的退货条件':action.dataset.hubIntent==='COMPLIANCE_CHECK'?'我想核查商品的合规要求':'我想查询商品使用与保养方法');return;} navigate(action.dataset.hubRoute); if(action.hasAttribute('data-hub-pending')) {agentFilter = 'all'; $('#hub-record-status').value = 'pending'; page = 1; renderRecords();} applySupportRequest(); return;}
    const link = event.target.closest('a[href]'); if(!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || link.target || link.hasAttribute('download')) return;
    const target = new URL(link.href,location.href); if(!sameWorkspace(target)) return; event.preventDefault(); if(target.pathname==='/workbench'&&target.searchParams.get('view')!=='overview'){window.hubAssistant?.open();return;} navigate(link.dataset.agentSwitch === 'support' ? remembered.support : link.dataset.agentSwitch === 'replenishment' ? lastReplenishment : target.href,{focus:true});
  });
  $('#hub-record-filter').addEventListener('submit',event => {event.preventDefault(); page = 1; renderRecords();});
  $('#hub-record-reset').addEventListener('click',() => {$('#hub-record-filter').reset(); agentFilter = 'all'; page = 1; renderRecords();});
  $('#hub-page-size').addEventListener('change',() => {page = 1; renderRecords();});
  $('#hub-prev-page').addEventListener('click',() => {page--; renderRecords();}); $('#hub-next-page').addEventListener('click',() => {page++; renderRecords();});
  $('#hub-refresh').addEventListener('click',() => window.hubSnapshots?.refresh());
  window.addEventListener('hub-snapshots-refreshed',() => {if(overview) overview.loadedAt=0;loadOverview(true);});
  $('.hub-menu').addEventListener('click',() => {const collapsed = document.body.classList.toggle('hub-sidebar-collapsed'); $('.hub-menu').setAttribute('aria-expanded',String(!collapsed)); $('.hub-menu').setAttribute('aria-label',collapsed ? '展开侧栏' : '收起侧栏');});
  window.addEventListener('popstate',() => {remember(); activate();}); window.addEventListener('hub-support-ready',applySupportRequest);
  window.addEventListener('hub-business-changed',() => {if(overview) overview.loadedAt = 0; if(routeKey() === 'overview') loadOverview(true);});
  window.addEventListener('hub-session-invalid',() => {overviewGeneration++; overview = null; overviewBusy = false; $('#hub-record-rows').replaceChildren(); $('#hub-activity-list').replaceChildren(); for(const node of document.querySelectorAll('[data-count],[data-side-count],[data-filter-count]')) node.textContent = '—';});
  for(const node of document.querySelectorAll('[data-hub-date]')) node.textContent = new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
  const refreshTimer = setInterval(() => {if(routeKey() === 'overview' && !document.hidden) loadOverview();},30000); window.addEventListener('pagehide',() => clearInterval(refreshTimer));
  remember(); activate();
})();
