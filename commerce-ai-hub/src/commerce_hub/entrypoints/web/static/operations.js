(() => {
'use strict';
const $=s=>document.querySelector(s);
if(!$('#operations-workbench'))return;
const active=()=>document.body.dataset.agent==='operations';
let latestRecords=null,snapshotPending=false;
function refreshSavedResults(){snapshotPending=false;wipe();config=null;if(active())activateOperations();}
function renderUpdateTime(){if(!latestRecords)return;const data=latestRecords;$('#ops-query-period').textContent=(data.queryWindow?'业务期间 '+data.queryWindow.fromDate+' 至 '+data.queryWindow.toDate+' · ':'')+'数据更新于 '+window.hubPresentation.time(window.hubSnapshots?.current?.completedAt||data.capturedAt);}
const human=value=>window.hubPresentation.readable(value);
const labels={purchaseOrders:'采购行',transportEvents:'运输节点',documents:'单证',receipts:'实收记录',qualityInspections:'质检',inventory:'库存',transfers:'调拨',orders:'订单',allocations:'订单分配',packages:'包裹',outbounds:'出库',trackingEvents:'末端轨迹',tickets:'催单/工单',returns:'退货',refunds:'退款凭据',voices:'客户反馈分类',cohorts:'售后统计样本',shippingPlans:'FBA发货计划',shipments:'FBA货件',fbaDeliveries:'FBA发货与接收',supplierDeliveries:'供应商送货',invoices:'商业发票登记'};
const reasonNames={"BOUNDED_ORIGINAL_ORDER_RETURNS":"已读取本次查询订单对应的退货记录","REFUND_STATUS_PRIORITY":"优先核查有退款状态的订单","SOURCE_PAGE_LIMIT":"达到采集上限，范围不完整","ERP_INVOICE_REGISTRATION_ONLY":"仅有商业发票登记，尚未独立核验","BOUNDED_SALES_WORKFLOW":"已读取本次查询范围内的销售记录","LEGACY_OR_UNMANAGED_ORDERS_HAVE_NO_EXACT_SHIPMENT_CHAIN":"历史或未托管订单缺少准确发货链","SOURCE_NOT_PROVIDED_OR_STORE_LINK_UNVERIFIED":"来源未接入或店铺关联尚未核实","PAGE_LIMIT_OR_SOURCE_CHANGED":"读取的记录数量达到上限，或资料已更新；本次资料尚未读全","NO_CUSTOMER_LAST_MILE_OR_POD_SOURCE":"未接入客户末端轨迹或签收凭证","ACTUAL_REFUND_TRANSACTION_EVIDENCE_NOT_CAPTURED":"尚缺实际退款交易凭据","NO_MATURE_ORDER_COMPLAINT_DENOMINATOR":"缺少已超过售后观察期的订单数量，暂时无法比较投诉率","BOUNDED_AUTHORIZED_ORDER_SUBSET":"仅核查本次读取到的授权订单","TENANT_SHARED_SUPPLY_NOT_STORE_ALLOCATED":"公司公共供应，尚未分配到具体店铺","PARTIAL_VOC_CAPTURE":"客户反馈只读取了一部分","NORMALIZED_RECORD_LIMIT":"读取的记录数量达到上限，资料尚未读全"};
const states={COMPLETE:'完整可核查',PARTIAL:'部分数据',UNAVAILABLE:'来源缺失',AVAILABLE:'已读取'};
let handlingItem=null,handlingRevision=0,handlingBusy=false,handlingRequest=0,handlingHistory=[],historyPage=1,handlingButton=null;
let config,csrf='',identity='',generation=0,analysisId=null,busy=false,recordRequest=0,recordPage=1,recordSize=10,coverage=[],coveragePage=1,coverageSize=5;
const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('cx-session'):null;
function el(tag,text){const n=document.createElement(tag);if(text!==undefined)n.textContent=human(text);return n;}
function wipe(){latestRecords=null;closeHandling(true);generation++;recordRequest++;analysisId=null;busy=false;recordPage=1;coveragePage=1;coverage=[];$('#ops-result').hidden=true;$('#ops-coverage-panel').hidden=true;$('#ops-progress').hidden=true;$('#ops-error').hidden=true;for(const id of ['#ops-records','#ops-record-pagination','#ops-coverage','#ops-coverage-pagination'])$(id).replaceChildren();mode();}
function invalidate(){wipe();location.replace('/login');}
channel?.addEventListener('message',invalidate);
async function session(){const r=await fetch('/auth/session',{cache:'no-store',credentials:'same-origin'});if(!r.ok){invalidate();throw new Error('登录已失效');}const x=await r.json();const key=JSON.stringify(x.identity)+x.csrfToken;if(identity&&identity!==key){invalidate();throw new Error('登录身份已变化');}identity=key;csrf=x.csrfToken;return x;}
async function api(path,body){await session();const r=await fetch('/api/v1/operations'+path,{method:body?'POST':'GET',cache:'no-store',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,...(body?{'Idempotency-Key':crypto.randomUUID()}:{})},...(body?{body:JSON.stringify(body)}:{})});const x=await r.json();await session();if(!r.ok){const failure=new Error(x.error?.code||'请求未完成');failure.status=r.status;throw failure;}return x;}
function error(e){if(e.status===403||['SOURCE_CHANGED','OPERATIONS_MAPPING_CHANGED','FACT_ACCESS_DENIED','ANALYSIS_ACCESS_DENIED','SOURCE_REVOKED','OPERATIONS_STORE_DENIED'].includes(e.message))wipe();$('#ops-error').hidden=false;$('#ops-error').textContent=window.hubPresentation.error(e.message);}
function mode(){if(!config)return;const item=config.stores.find(x=>x.id===$('#ops-store').value);$('#ops-run').disabled=!item||busy||!$('#ops-question').value.trim();$('#ops-run').textContent=busy?'正在核查…':'重新核查';}
async function loadConfig(){const c=await api('/config');config=c;const old=$('#ops-store').value||new URLSearchParams(location.search).get('store')||'';$('#ops-store').replaceChildren();for(const s of c.stores){const op=el('option',s.label);op.value=s.id;$('#ops-store').append(op);}if(c.stores.some(s=>s.id===old))$('#ops-store').value=old;$('#ops-store').disabled=false;mode();}
function reason(value){if(!value)return '—';return String(value).split(';').map(raw=>{const key=raw.trim();if(reasonNames[key])return reasonNames[key];if(key.startsWith('UNLINKED_RECEIPT_LINES='))return '未验证采购关联的收货行数：'+key.split('=')[1];if(key.startsWith('NORMALIZATION_IN_SCOPE_ROWS='))return '部分业务记录信息不完整，请核对原始资料';return /[\u4e00-\u9fff]/.test(key)?key.replace(/[A-Z][A-Z_]{3,}:?\s*/g,''):'部分来源未完整读取或关联尚未核实';}).join('；');}
function renderCoverage(){const body=$('#ops-coverage');body.replaceChildren();for(const [name,v] of coverage.slice((coveragePage-1)*coverageSize,coveragePage*coverageSize)){const tr=el('tr');for(const text of [labels[name]||'业务资料',states[v.status]||'需核实',(v.scopeLevel==='TENANT_SHARED'?'公司公共供应 · ':'')+(states[v.coverage]||'需核实'),v.records,reason(v.reason)])tr.append(el('td',text));body.append(tr);}window.hubPagination.controls($('#ops-coverage-pagination'),{page:coveragePage,pageSize:coverageSize,total:coverage.length,label:'数据来源分页'},(page,size)=>{coveragePage=page;coverageSize=size;renderCoverage();});}
function recordControls(total,disabled=false){window.hubPagination.controls($('#ops-record-pagination'),{page:recordPage,pageSize:recordSize,total,disabled,label:'记录问题分页'},(page,size)=>{const id=analysisId;readRecords(page,size).catch(error).finally(()=>{if(id===analysisId)recordControls(Number($('#ops-record-pagination').dataset.total||0));});});}
async function readRecords(page=1,size=recordSize){const id=analysisId,gen=generation,serial=++recordRequest;if(!id)return;const known=Number($('#ops-record-pagination').dataset.total||0);recordControls(known,true);let data;try{data=await api('/analyses/'+id+'/records?page='+page+'&pageSize='+size);}catch(e){if(gen===generation&&id===analysisId&&serial===recordRequest)throw e;return;}if(gen!==generation||id!==analysisId||serial!==recordRequest)return;if(data.storeId!==$('#ops-store').value)return;recordPage=data.pagination.page;recordSize=data.pagination.pageSize;const total=data.pagination.totalRows;$('#ops-record-pagination').dataset.total=String(total);const body=$('#ops-records');body.replaceChildren();for(const item of data.items){const row=el('tr'),record=el('td'),product=el('td'),stage=el('td',(item.stages||[]).join(' / ')),issues=el('td');record.append(el('strong',item.recordLabel));product.append(el('span',item.sku?'商品货号 '+item.sku:'商品信息待核实'),el('small',item.warehouse?'仓库 '+item.warehouse:'仓库信息待核实'));const list=el('ul');for(const problem of item.problems){const li=el('li',problem.message);if(problem.severity==='HIGH')li.className='ops-problem-high';list.append(li);}issues.append(list);const action=el('td'),button=el('button','操作');button.type='button';button.setAttribute('aria-label','操作 '+item.recordLabel);button.addEventListener('click',()=>openHandling(item,button));action.append(button);if(item.processing?.state!=='OPEN'&&item.processing?.stateLabel)action.append(el('small',item.processing.stateLabel));row.append(record,product,stage,issues,action);body.append(row);}$('#ops-record-empty').hidden=total!==0;$('#ops-status').textContent='共 '+total+' 条记录需要核对';$('#ops-result').hidden=false;latestRecords=data;renderUpdateTime();recordControls(total);coverage=Object.entries(data.coverage||{});coveragePage=1;renderCoverage();$('#ops-coverage-panel').hidden=false;}
function closeHandling(force=false){if(handlingBusy&&!force)return;handlingRequest++;handlingItem=null;handlingBusy=false;handlingHistory=[];$('#ops-handling').close();$('#ops-handling-history').replaceChildren();$('#ops-handling-pagination').replaceChildren();$('#ops-handling-note').value='';if(snapshotPending){snapshotPending=false;queueMicrotask(refreshSavedResults);}} 
function renderHistory(){const root=$('#ops-handling-history');root.replaceChildren();for(const entry of handlingHistory.slice((historyPage-1)*5,historyPage*5)){const item=el('article');item.append(el('strong',entry.stateLabel),el('p',entry.note),el('small',window.hubPresentation.time(entry.at)+' · '+entry.actorId));root.append(item);}if(!handlingHistory.length)root.append(el('p','尚无处理记录'));window.hubPagination.controls($('#ops-handling-pagination'),{page:historyPage,pageSize:5,total:handlingHistory.length,label:'问题处理记录分页'},page=>{historyPage=page;renderHistory();});}
function showHandling(data){handlingItem=data.record;handlingRevision=data.processing.revision;handlingHistory=data.processing.history;historyPage=1;$('#ops-handling-title').textContent=data.record.recordLabel;$('#ops-handling-meta').textContent=(data.record.sku?'商品货号 '+data.record.sku+' · ':'')+(data.record.stages||[]).join(' / ')+' · '+data.processing.stateLabel;$('#ops-handling-problems').replaceChildren(...data.record.problems.map(p=>el('li',p.message)));const links=$('#ops-handling-links');links.replaceChildren();for(const item of data.entryPoints){const a=el('a',item.label+(item.external?' ↗':' →'));a.href=item.url;if(item.external){a.target='_blank';a.rel='noopener';}else a.addEventListener('click',()=>closeHandling(true));links.append(a);}$('#ops-handling-state').value=data.processing.state==='OPEN'?'IN_PROGRESS':data.processing.state;$('#ops-handling-note').value=data.processing.note;renderHistory();}
async function openHandling(item,button){const gen=generation,id=analysisId,serial=++handlingRequest;if(!id)return;button.disabled=true;try{const data=await api('/analyses/'+id+'/records/'+item.recordKey+'/handling');if(gen!==generation||id!==analysisId||serial!==handlingRequest)return;handlingButton=button;showHandling(data);$('#ops-handling-error').hidden=true;$('#ops-handling-error').textContent='';$('#ops-handling-status').hidden=true;$('#ops-handling-status').textContent='';$('#ops-handling-save').disabled=false;$('#ops-handling').showModal();$('#ops-handling-note').focus();}catch(e){if(gen===generation&&id===analysisId)error(e);}finally{button.disabled=false;}}
$('#ops-handling-close').onclick=()=>closeHandling();$('#ops-handling').addEventListener('cancel',event=>{event.preventDefault();closeHandling();});
$('#ops-handling-form').addEventListener('submit',async event=>{event.preventDefault();if(!handlingItem||handlingBusy)return;const gen=generation,id=analysisId,item=handlingItem,serial=handlingRequest;handlingBusy=true;$('#ops-handling-save').disabled=true;$('#ops-handling-error').hidden=true;$('#ops-handling-status').hidden=true;try{const data=await api('/analyses/'+id+'/records/'+item.recordKey+'/handling',{revision:handlingRevision,state:$('#ops-handling-state').value,note:$('#ops-handling-note').value.trim()});if(gen!==generation||id!==analysisId||serial!==handlingRequest)return;handlingRevision=data.processing.revision;handlingHistory=data.processing.history;historyPage=1;renderHistory();$('#ops-handling-meta').textContent=(item.sku?'商品货号 '+item.sku+' · ':'')+item.stages.join(' / ')+' · '+data.processing.stateLabel;$('#ops-handling-status').hidden=false;$('#ops-handling-status').textContent='处理记录已保存';let state=handlingButton.parentElement.querySelector('small');if(!state){state=el('small');handlingButton.after(state);}state.textContent=data.processing.stateLabel;}catch(e){if(gen===generation&&serial===handlingRequest){$('#ops-handling-error').hidden=false;$('#ops-handling-error').textContent=e.message==='OPERATIONS_HANDLING_CHANGED'?'处理记录已更新，请关闭后重新打开。':window.hubPresentation.error(e.message);if(e.status===403||e.message==='SOURCE_CHANGED')error(e);}}finally{if(gen===generation&&serial===handlingRequest){handlingBusy=false;$('#ops-handling-save').disabled=false;}}});
$('#ops-agent').value=new URLSearchParams(location.search).get('agent')==='supply'?'SUPPLY_OPERATIONS':'SERVICE_OPERATIONS';
function syncHeading(){const supply=$('#ops-agent').value==='SUPPLY_OPERATIONS';$('#ops-heading').textContent=supply?'供应运营分析':'履约与售后分析';$('#ops-scope-note').textContent=supply?'运输与单证 / 到仓与质检 / 库存管理':'订单履约 / 配送交付 / 客户与售后';for(const link of document.querySelectorAll('[data-ops-tab]')){const selected=link.dataset.opsTab===$('#ops-agent').value;link.classList.toggle('is-active',selected);if(selected)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');}}
let initializing=false;
async function activateOperations(){
  if(!active()){wipe();return;}
  const params=new URLSearchParams(location.search),scenario=params.get('agent')==='supply'?'SUPPLY_OPERATIONS':'SERVICE_OPERATIONS';
  if($('#ops-agent').value!==scenario){wipe();$('#ops-agent').value=scenario;}
  syncHeading();
  if(!config){
    if(initializing)return;
    initializing=true;
    try{await loadConfig();}catch(e){if(active())error(e);return;}finally{initializing=false;}
    if(!active())return;
  }
  const store=new URLSearchParams(location.search).get('store');
  if(store&&config.stores.some(s=>s.id===store)&&$('#ops-store').value!==store){wipe();$('#ops-store').value=store;}
  mode();
  if(!analysisId&&!busy)await loadAnalysis();
}
async function loadAnalysis(refresh=false){
  if(!active()||!config||busy||!config.stores.some(s=>s.id===$('#ops-store').value)||!$('#ops-question').value.trim())return;
  wipe();
  const gen=generation,store=$('#ops-store').value,scenario=$('#ops-agent').value;
  busy=true;mode();$('#ops-progress').hidden=false;
  $('#ops-progress').textContent=refresh?'正在读取店铺最新数据并重新核查，请稍候…':'正在加载当前店铺已保存的核查结果…';
  try{
    const created=await api(refresh?'/analyses':'/snapshots',{storeId:store,scenario,question:$('#ops-question').value.trim()});
    if(gen!==generation)return;
    const id=created.analysisId;
    if(typeof id!=='string'||!id)throw new Error('OPERATIONS_ANALYSIS_CREATE_FAILED');
    analysisId=id;
    if(['SUCCEEDED','DEGRADED','BLOCKED'].includes(created.state)){await readRecords(1);return;}
    for(let n=0;n<180;n++){
      if(gen!==generation||analysisId!==id||!active())return;
      const v=await api('/analyses/'+id);
      if(gen!==generation||analysisId!==id)return;
      if(['SUCCEEDED','DEGRADED','BLOCKED'].includes(v.state)){await readRecords(1);return;}
      if(['FAILED','CANCELLED'].includes(v.state))throw new Error('OPERATIONS_ANALYSIS_FAILED');
      $('#ops-progress').textContent=v.state==='PENDING'?'当前店铺的核查已排队，完成后会自动显示结果…':'正在核查当前店铺的业务记录，完成后会自动显示结果…';
      await new Promise(r=>setTimeout(r,700));
    }
    throw new Error('OPERATIONS_ANALYSIS_PENDING');
  }catch(e){if(gen===generation)error(e);}finally{if(gen===generation){busy=false;$('#ops-progress').hidden=true;mode();}}
}
$('#ops-agent').addEventListener('change',()=>{wipe();syncHeading();const url=new URL('/workbench/operations',location.origin);url.searchParams.set('agent',$('#ops-agent').value==='SUPPLY_OPERATIONS'?'supply':'service');if($('#ops-store').value)url.searchParams.set('store',$('#ops-store').value);window.hubWorkspace.navigate(url.href);});
$('#ops-store').addEventListener('change',()=>{wipe();mode();const url=new URL(location.href);url.searchParams.set('store',$('#ops-store').value);history.replaceState(null,'',url.pathname+url.search);loadAnalysis();});
$('#ops-question').addEventListener('input',wipe);
$('#ops-run').addEventListener('click',()=>loadAnalysis(true));
window.addEventListener('focus',()=>{if(active())session().catch(error);});setInterval(()=>{if(active())session().catch(error);},15000);
window.addEventListener('hub-snapshot-status',renderUpdateTime);
window.addEventListener('hub-snapshots-refreshed',()=>{if(handlingItem||handlingBusy){snapshotPending=true;$('#ops-status').textContent='数据已更新，已保留当前填写内容；关闭操作窗口后更新清单。';return;}refreshSavedResults();});
window.addEventListener('hub-route-change',activateOperations);window.addEventListener('hub-session-invalid',()=>{latestRecords=null;wipe();});activateOperations();
})();
