<script setup lang="ts">
import {computed,onBeforeUnmount,onMounted,reactive,ref,watch,nextTick} from 'vue'
import {api,ApiFailure} from '../api'
import {inventoryApi} from '../inventoryApi'
import type {InventoryConfig} from '../inventoryTypes'
import {metricText} from '../inventoryTypes'
import type {QueueRow,ScanQuery,ScanResult} from '../queueTypes'
import {useWorkbench} from '../stores/workbench'
import {errorText,timeText,label} from '../presentation'
import {numberText} from '../numberFormat'
import ResultPagination from './ResultPagination.vue'
import InventoryPicker from './InventoryPicker.vue'
import ActionPanel from './ActionPanel.vue'
import MetricGrid from './MetricGrid.vue'
import DailyChart from './DailyChart.vue'
import ClaimList from './ClaimList.vue'
import {useWorkspaceSnapshots} from '../composables/useWorkspaceSnapshots'
const props=defineProps<{active:boolean}>()
const store=useWorkbench()
const config=ref<(InventoryConfig & {canCapture:boolean})|null>(null),result=ref<ScanResult|null>(null),selected=ref<QueueRow|null>(null)
const busy=ref(false),status=ref(''),error=ref(''),opening=ref(false),dialog=ref<HTMLDialogElement|null>(null)
const query=reactive<ScanQuery>({dateFrom:'',dateTo:'',storeIds:[],warehouseIds:[],keyword:'',safetyDays:7,page:1,pageSize:20,approvalState:'ALL'})
let generation=0,detailGeneration=0,syncingDefaults=false,returnFocus:HTMLElement|null=null
const pendingRefresh=ref(false),refreshReviewRequired=ref(false)
const {updatedAt}=useWorkspaceSnapshots(()=>{
 if(selected.value||busy.value||opening.value||store.busy){pendingRefresh.value=true;refreshReviewRequired.value=true;status.value='数据已更新，已保留当前填写内容；关闭处理窗口后自动更新清单。';return}
 reset();if(props.active)run(query.page)
})
watch(()=>[selected.value,busy.value,opening.value,store.busy],()=>{
 if(pendingRefresh.value&&!selected.value&&!busy.value&&!opening.value&&!store.busy){pendingRefresh.value=false;reset();if(props.active)run(query.page)}
})
watch(()=>JSON.stringify([query.keyword,query.storeIds,query.warehouseIds,query.approvalState,query.dateFrom,query.dateTo,query.safetyDays]),()=>{if(syncingDefaults)return;reset()},{flush:'sync'})
const states=[['ALL','全部审批状态'],['NOT_SUBMITTED','待提交审批'],['PENDING_APPROVAL','待审批'],['APPROVED','已审批'],['EXECUTING','提交中'],['EXECUTED','已提交 ERP']]
const report=computed(()=>store.report)
const needsReview=computed(()=>refreshReviewRequired.value||store.proposal?.sourceCurrent===false||!!selected.value?.proposal&&!selected.value.proposal.sourceCurrent||!!store.error&&!report.value)
const canApprove=computed(()=>!!result.value?.permissions.approve&&(!!result.value?.permissions.admin||store.proposal?.confirmedBy!==result.value?.permissions.actorId)&&selected.value?.proposal?.canApprove!==false)
function deactivate(){generation++;busy.value=false;status.value='';if(selected.value)close()}
function reset(){deactivate();result.value=null;error.value='';refreshReviewRequired.value=false}
defineExpose({invalidate:reset,deactivate})
function changePage(page:number,size:number){run(page,size)}
function close(){detailGeneration++;opening.value=false;const hadSelection=!!selected.value;selected.value=null;dialog.value?.close();if(hadSelection){const g=store.generation+1;store.$reset();store.generation=g}returnFocus?.focus({preventScroll:true});returnFocus=null}
function sessionInvalid(){reset()}
onMounted(()=>window.addEventListener('hub-session-invalid',sessionInvalid))
onBeforeUnmount(()=>{generation++;close();window.removeEventListener('hub-session-invalid',sessionInvalid)})
async function run(page=1,size=query.pageSize,refresh=false){
 const token=++generation;busy.value=true;error.value='';status.value='正在扫描全部商品库存与补货需求…'
 try{
   const cfg=await api.scanConfig();if(token!==generation)return
   const defaults=!config.value||(query.dateFrom===config.value.defaultDateFrom&&query.dateTo===config.value.defaultDateTo)
   config.value=cfg
  if(cfg.mappingRequired)throw new Error('请先在 ERP 录入店铺并保存店铺连接映射。')
  syncingDefaults=true
   if(defaults||!query.dateFrom)query.dateFrom=cfg.defaultDateFrom
   if(defaults||!query.dateTo)query.dateTo=cfg.defaultDateTo
  syncingDefaults=false
  const days=(Date.parse(query.dateTo)-Date.parse(query.dateFrom))/86400000+1
  if(!Number.isFinite(days)||days<1||days>365)throw new Error('销量日期范围须为 1—365 天，包含开始和结束日期。')
  if(!Number.isInteger(query.safetyDays)||query.safetyDays<0||query.safetyDays>30)throw new Error('安全库存天数须为 0—30 的整数。')
  query.page=page;query.pageSize=size
  const request=JSON.parse(JSON.stringify(query)) as ScanQuery
  const stores=request.storeIds.length?request.storeIds:cfg.stores.map(s=>s.id)
  async function capture(){
   if(!cfg.canCapture)throw new Error('请由补货经办员工先读取最新库存，再返回此页审批。')
   status.value='正在读取 ERP 最新库存和销量，随后自动扫描补货需求…'
   await inventoryApi.capture({dateFrom:request.dateFrom,dateTo:request.dateTo,storeIds:stores})
  }
  if(cfg.canCapture&&cfg.sourceMode==='erp-readonly'&&(refresh||cfg.freshness?.status==='STALE'||stores.some(s=>cfg.captureRequiredStoreIds?.includes(s))))await capture()
  if(token!==generation)return
  let data:ScanResult
  try{data=await api.scan(request)}catch(e){
   if(!(e instanceof ApiFailure)||!['INVENTORY_CAPTURE_REQUIRED','INVENTORY_WINDOW_CAPTURE_REQUIRED'].includes(e.code))throw e
   await capture();if(token!==generation)return;data=await api.scan(request)
  }
  if(token!==generation)return
  result.value=data;query.page=data.pagination.page;status.value=''
 }catch(e){if(token===generation){error.value=errorText(e);result.value=null;status.value=''}}finally{if(token===generation)busy.value=false}
}
watch(()=>props.active,value=>{if(!value)deactivate();else if(!busy.value)run(result.value?.pagination.page||1)},{immediate:true})
async function open(row:QueueRow,event:MouseEvent){
 returnFocus=event.currentTarget as HTMLElement;selected.value=row;const token=++detailGeneration;opening.value=true
 await nextTick();dialog.value?.showModal()
 try{await store.openQueueRow(row)}catch(e){if(token===detailGeneration)store.error=errorText(e)}finally{if(token===detailGeneration)opening.value=false}
}
async function recalculate(){
 if(!selected.value)return
 const row=selected.value,token=++detailGeneration,snapshotAt=updatedAt.value;opening.value=true
 try{await store.reanalyzeCurrent(row.inventoryContext);if(token===detailGeneration&&store.report){selected.value={...row,inventoryContext:{...store.inventoryContext!},proposal:null,approvalState:'NOT_SUBMITTED',approvalLabel:'待提交审批'};if(snapshotAt===updatedAt.value)refreshReviewRequired.value=false}}finally{if(token===detailGeneration)opening.value=false}
}
async function action(kind:'propose'|'approve'|'execute'|'reconcile',payload?:Record<string,string|number>){
 const token=detailGeneration
 if(kind==='propose')await store.createProposal(payload||{})
 else if(kind==='approve')await store.approve('')
 else if(kind==='execute')await store.execute()
 else await store.reconcile()
 if(token!==detailGeneration)return
 if(store.proposal&&selected.value){
  const p=store.proposal,permissions=result.value?.permissions
  selected.value={...selected.value,approvalState:p.state,approvalLabel:label(p.state),proposal:{id:p.id,analysisId:p.analysisId,state:p.state,sourceCurrent:!store.error,analysisReadable:true,canApprove:!!permissions?.approve&&(permissions.admin||p.confirmedBy!==permissions.actorId),canExecute:!!permissions?.execute}}
 }
 await run(query.page,query.pageSize)
 const saved=result.value?.items.find(row=>row.id===selected.value?.id)
 if(saved)selected.value=saved
}
</script>
<template>
 <main class="replenishment-queue">
   <header class="queue-heading"><div><h1>补货分析与审批</h1><p>自动扫描商品库存、销量和到货计划，列出需要补货的商品，逐行处理与审批。</p></div><div><small v-if="result">数据更新于 {{timeText(updatedAt||result.capturedAt)}}</small><button class="primary" :disabled="busy" @click="run(1,query.pageSize,true)">{{busy?'扫描中…':'重新扫描'}}</button></div></header>
  <div class="scan-summary" v-if="result"><span>已扫描 <strong>{{numberText(result.summary.scannedRows)}}</strong> 个店仓商品</span><span>需要补货 <strong>{{numberText(result.summary.candidateRows)}}</strong> 条 / {{result.summary.candidateSkus}} 个规格</span><span>待审批 <strong>{{result.summary.pendingApproval}}</strong> 条</span><span>待提交审批 <strong>{{result.summary.notSubmitted}}</strong> 条</span></div>
  <form class="queue-filters" @submit.prevent="run(1)">
   <label>筛选商品<input id="queue-keyword" v-model="query.keyword" placeholder="输入货号或商品名称筛选" :disabled="busy"/></label>
   <InventoryPicker v-if="config" id="queue-stores" title="店铺" :options="config.stores" v-model="query.storeIds" />
   <InventoryPicker v-if="config" id="queue-warehouses" title="仓库" :options="config.options.warehouses" v-model="query.warehouseIds" />
   <label>审批状态<select id="queue-state" v-model="query.approvalState" :disabled="busy"><option v-for="[key,name] in states" :key="key" :value="key">{{name}}</option></select></label>
   <button type="submit" :disabled="busy">筛选</button>
   <details class="scan-settings"><summary>扫描设置</summary><div><label>销量开始日期<input type="date" v-model="query.dateFrom" required/></label><label>销量结束日期<input type="date" v-model="query.dateTo" required/></label><label>安全库存天数<input type="number" min="0" max="30" v-model.number="query.safetyDays" required/></label><span>按每个商品的采购交期、最小起订量和箱规测算。</span></div></details>
  </form>
  <p v-if="status" class="queue-status" role="status">{{status}}</p><p v-if="error" class="queue-error" role="alert">{{error}}</p>
  <section v-if="result" class="queue-results" aria-label="需要补货的商品清单" :aria-busy="busy">
   <div class="list-heading"><h2>需要补货的商品</h2><span>销量期间 {{result.salesWindow.fromDate}} 至 {{result.salesWindow.toDate}} · {{result.pagination.totalRows}} 条</span></div>
   <div class="queue-table-scroll"><table><colgroup><col style="width:19%"/><col style="width:19%"/><col style="width:8%"/><col style="width:10%"/><col style="width:10%"/><col style="width:16%"/><col style="width:10%"/><col style="width:8%"/></colgroup><thead><tr><th>商品 / 规格</th><th>店铺 / 仓库</th><th>可用库存</th><th>日均销量</th><th>建议补货</th><th>补货原因</th><th>审批状态</th><th>操作</th></tr></thead><tbody><tr v-for="row in result.items" :key="row.id" data-testid="replenishment-row" :data-row-id="row.id"><td><strong>{{row.productName||'商品名称待补充'}}</strong><span>{{row.sku}}</span><small>{{row.color||'颜色待确认'}} / {{row.size||'尺码待确认'}}</small></td><td>{{row.storeName||'当前授权店铺'}}<span>{{row.warehouseName||'仓库名称待确认'}}</span></td><td class="number">{{metricText(row.metrics.available)}}<small>件</small></td><td class="number">{{numberText(row.metrics.dailyDemand.value,2)}}<small>件 / 天</small></td><td class="number recommended">{{numberText(row.metrics.replenishmentQty.value)}}<small>件</small></td><td>{{row.reason}}<small v-if="row.metrics.suggestedOrderDate.value">建议下单 {{row.metrics.suggestedOrderDate.value}}</small></td><td><b class="approval-state" :class="row.approvalState">{{row.approvalLabel}}</b><small v-if="row.proposal&&!row.proposal.sourceCurrent" class="review-text">资料已更新，需复核</small></td><td><button class="handle" :disabled="busy||opening" :aria-label="'处理 '+row.sku+' '+row.storeId+' '+row.warehouseId" @click="open(row,$event)">处理</button></td></tr></tbody></table></div>
   <p v-if="!result.items.length" class="queue-empty">{{query.approvalState==='ALL'?'当前筛选范围内没有需要补货的商品。':'当前筛选范围内没有符合该审批状态的补货记录。'}}</p>
   <ResultPagination :page="result.pagination.page" :page-size="result.pagination.pageSize" :total="result.pagination.totalRows" label="补货清单分页" :disabled="busy" @change="changePage" />
  </section>
  <dialog ref="dialog" class="handling-dialog" aria-labelledby="replenishment-handling-title" @cancel.prevent="close" @click="($event.target===dialog)&&close()">
   <template v-if="selected"><header class="handling-header"><div><h2 id="replenishment-handling-title">处理补货 · {{selected.productName}}</h2><p>{{selected.sku}} · {{selected.storeName}} · {{selected.warehouseName}}</p></div><button @click="close">关闭</button></header>
   <div class="handling-body"><p v-if="store.error" class="queue-error" role="alert">{{errorText(store.error)}}</p><p v-if="opening" class="queue-status" role="status">正在准备此商品的分析与审批资料…</p>
    <div v-if="needsReview&&!opening" class="source-review"><div><strong>这条建议的资料需要重新核对</strong><p>当前列表已按最新库存测算。重新测算后，核对采购条件并提交新的审批。</p></div><button v-if="result?.permissions.create" :disabled="opening||store.busy" @click="recalculate">按最新库存重新测算</button></div>
    <div class="handling-layout"><section class="handling-analysis"><template v-if="report?.result"><MetricGrid :metrics="report.result.metrics"/><DailyChart :rows="report.result.daily"/><ClaimList :claims="report.result.claims" :gaps="report.result.gaps" :evidence="report.result.evidence" :basis="report.result.ruleBasis" :rules-only="!report.aiVerified"/></template><template v-else><section class="candidate-summary"><h3>本次扫描结果</h3><p>{{selected.reason}}</p><dl><div><dt>可用库存</dt><dd>{{metricText(selected.metrics.available)}} 件</dd></div><div><dt>库存缺口</dt><dd>{{numberText(selected.metrics.netGap.value)}} 件</dd></div><div><dt>建议补货</dt><dd>{{numberText(selected.metrics.replenishmentQty.value)}} 件</dd></div><div><dt>日均销量</dt><dd>{{numberText(selected.metrics.dailyDemand.value,2)}} 件/天</dd></div></dl><p>数量已考虑采购交期、安全库存、最小起订量及装箱数量。</p></section><section class="candidate-basis" aria-label="本次扫描的补货计算依据"><h3>本次扫描依据</h3><p>销量期间：{{selected.inventoryContext.dateFrom}} 至 {{selected.inventoryContext.dateTo}}。以下为当前店铺与仓库的库存和采购资料。</p><dl><div><dt>采购交期</dt><dd>{{numberText(selected.metrics.leadDays.value)}} 天</dd></div><div><dt>安全库存</dt><dd>{{numberText(selected.metrics.safetyDays.value)}} 天</dd></div><div><dt>目标库存</dt><dd>{{numberText(selected.metrics.targetStock.value)}} 件</dd></div><div><dt>最小起订量</dt><dd>{{numberText(selected.metrics.moq.value)}} 件</dd></div><div><dt>每箱件数</dt><dd>{{numberText(selected.metrics.pack.value)}} 件</dd></div><div><dt>供应商</dt><dd>{{selected.supplierName||'待补充'}}</dd></div></dl><p>目标库存按日均销量、采购交期与安全库存天数计算；扣除可用库存和已核实的有效在途，再按起订量与每箱件数调整。</p><p v-if="selected.metrics.netGap.reason" class="basis-warning">{{selected.metrics.netGap.reason}}</p><p v-if="selected.proposal&&!selected.proposal.sourceCurrent" class="basis-warning">右侧保留已提交的采购建议；请对照当前结果重新测算后，再继续审批。</p></section></template></section>
    <ActionPanel :procurement-draft="store.procurementDraft" :result="report?.result??null" :proposal="store.proposal" :execution="store.execution" :busy="store.busy||opening" :initializing="opening" :scoped="true" :store-name="selected.storeName||undefined" :embedded="true" :review-required="needsReview" :can-create="result?.permissions.create" :can-approve="!!canApprove" :can-execute="!!result?.permissions.execute&&selected.proposal?.canExecute!==false" @propose="action('propose',$event)" @approve="action('approve')" @execute="action('execute')" @reconcile="action('reconcile')"/>
   </div></div></template>
  </dialog>
 </main>
</template>
<style scoped>
.replenishment-queue{padding:18px 20px;color:#284563}.queue-heading{display:flex;align-items:center;justify-content:space-between;gap:20px;background:#fff;border:1px solid #dfe7f3;border-left:3px solid #2580eb;border-radius:6px;padding:15px 18px}.queue-heading h1{font-size:21px;margin:0 0 7px;color:#193f68}.queue-heading p{margin:0;font-size:14px;color:#5e7692}.queue-heading>div:last-child{display:flex;align-items:center;gap:16px;flex-shrink:0}.queue-heading small{font-size:13px;color:#657e9b}.scan-summary{display:flex;gap:24px;flex-wrap:wrap;margin:12px 0;padding:12px 16px;background:#fff;border:1px solid #dfe7f3;border-radius:5px;font-size:14px}.scan-summary strong{font-size:18px;color:#2166ab;font-weight:600}.queue-filters{background:#fff;border:1px solid #dfe7f3;border-radius:5px;padding:14px 16px;display:grid;grid-template-columns:1.5fr 1.1fr 1.1fr 1fr auto;gap:12px;align-items:end}.queue-filters label{display:flex;flex-direction:column;gap:6px;font-size:13px;color:#526c89}.queue-filters input,.queue-filters select{width:100%;min-width:0;min-height:36px;font:inherit;color:#284c73;background:#f9fbfe;border:1px solid #dce6f3;border-radius:4px;padding:7px 10px}.scan-settings{grid-column:1/-1;font-size:13px;color:#5c7898}.scan-settings summary{cursor:pointer}.scan-settings>div{display:flex;align-items:end;gap:14px;margin-top:12px;border-top:1px solid #e7edf5;padding-top:12px}.scan-settings label{width:170px}.scan-settings span{margin-bottom:9px;color:#667d96}.queue-status,.queue-error{font-size:14px;line-height:1.6;padding:10px 12px;background:#f0f7ff;border:1px solid #d9e7f7;border-radius:4px}.queue-error{color:#a33848;background:#fff3f4;border-color:#efd5db}.queue-results{margin-top:12px;background:#fff;border:1px solid #dfe7f3;border-radius:5px;padding:0 16px 14px}.list-heading{display:flex;align-items:center;justify-content:space-between;gap:15px;padding:15px 0}.list-heading h2{font-size:15px;margin:0}.list-heading span{font-size:13px;color:#647d98}.queue-table-scroll{overflow-x:auto}table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:14px}th{background:#f1f6fd;color:#54708f;font-weight:500;text-align:left}th,td{padding:10px 9px;border-bottom:1px solid #e3ecf7;line-height:1.6;vertical-align:top;overflow-wrap:anywhere}td>span,td>small{display:block;color:#617995;margin-top:3px;font-size:13px}td strong{font-weight:500;color:#295982}.number{font-variant-numeric:tabular-nums}.recommended{color:#196cc0;font-weight:600}.approval-state{display:inline-block;font-size:13px;font-weight:500;border-radius:4px;background:#eff3f8;color:#586f8b;padding:3px 7px;white-space:nowrap}.PENDING_APPROVAL{background:#fff5dd;color:#966c1c}.APPROVED,.EXECUTED{background:#eaf6f0;color:#35795e}.EXECUTING{background:#e9f2ff;color:#2169b1}.review-text{color:#986f33!important}.handle{padding:5px 12px;white-space:nowrap;color:#2376d0;border:1px solid #c7ddf7;background:#f5f9ff;font-size:14px}.queue-empty{padding:26px;text-align:center;color:#637b96;font-size:14px}.handling-dialog{position:fixed;inset:0;margin:auto;height:fit-content;overflow:auto;width:min(1320px,calc(100vw - 70px));max-width:none;max-height:calc(100vh - 50px);padding:0;border:1px solid #d6e4f4;border-radius:8px;color:#294968;background:#f4f7fc;box-shadow:0 12px 55px #183b692b}.handling-dialog::backdrop{background:#142a4a77}.handling-header{display:flex;align-items:start;justify-content:space-between;gap:15px;padding:16px 20px;background:#fff;border-bottom:1px solid #dfe8f3;position:sticky;top:0;z-index:2}.handling-header h2{margin:0;font-size:18px;color:#244e79}.handling-header p{margin:6px 0 0;color:#5d7691;font-size:13px}.handling-body{padding:14px}.handling-body>.queue-error,.handling-body>.queue-status{margin:0 0 12px}.handling-layout{display:grid;grid-template-columns:minmax(0,1fr) 340px;align-items:start;gap:14px}.handling-analysis{min-width:0;display:flex;flex-direction:column;gap:12px}.source-review{display:flex;align-items:center;justify-content:space-between;gap:15px;padding:12px;background:#fff7e6;border:1px solid #ecd6aa;border-radius:5px;margin-bottom:12px;font-size:14px}.source-review p{margin:5px 0 0;font-size:13px;color:#846831}.source-review button{flex-shrink:0}.candidate-basis{padding:16px;background:#fff;border:1px solid #dfe7f3;border-radius:6px;font-size:14px}.candidate-basis h3{margin:0;font-size:15px}.candidate-basis p{line-height:1.8;color:#5a728e}.candidate-basis dl{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px 18px}.candidate-basis dt{color:#627b96;font-size:13px}.candidate-basis dd{margin:5px 0 0;color:#2a5683;overflow-wrap:anywhere}.candidate-basis .basis-warning{background:#fff7e8;border:1px solid #f0dfbd;border-radius:4px;padding:9px 12px;color:#88662e}.candidate-summary{padding:16px;background:#fff;border:1px solid #dfe7f3;border-radius:6px;font-size:14px}.candidate-summary h3{margin:0;font-size:15px}.candidate-summary p{line-height:1.7;color:#59718d}.candidate-summary dl{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}.candidate-summary dl>div{background:#f4f8fe;padding:12px;border-radius:5px}.candidate-summary dt{font-size:13px;color:#5c7590}.candidate-summary dd{margin:6px 0 0;font-size:18px;color:#255c92}
</style>
