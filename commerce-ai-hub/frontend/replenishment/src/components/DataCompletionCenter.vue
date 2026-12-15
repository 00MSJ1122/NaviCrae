<script setup lang="ts">
import {computed,onMounted,onBeforeUnmount,ref,reactive,watch} from 'vue'
import {inventoryApi} from '../inventoryApi'
import type {InputField, ManualInputAudit} from '../types'
import {label,readable,timeText,errorText} from '../presentation'
import ResultPagination from './ResultPagination.vue'
import {usePagination} from '../composables/usePagination'
import InputCompletion from './InputCompletion.vue'
import {useWorkspaceSnapshots} from '../composables/useWorkspaceSnapshots'
const emit=defineEmits<{changed:[]}>()

interface Item {sku:string;storeName?:string;productName?:string;storeId:string;warehouseId:string|null;warehouseName:string|null;sourceVersion:string;dateFrom:string;dateTo:string;fields:InputField[];issues:InputField[];audit:ManualInputAudit|null}
interface Issue {id:string;sourceHash:string;sourceVersion:string;captureStoreId:string;sourceType:string;sourceId:string;sku:string|null;storeId:string;warehouseName?:string;reason:string}
interface Center {items:Item[];capturedAt:string;freshness:{status:string;reason:string|null};attributionIssues:Issue[];pagination:{totalRows:number;hasMore:boolean}}
const data=ref<Center|null>(null), selected=ref<Item|null>(null),busy=ref(false),error=ref(''),status=ref('')
const keyword=ref(new URLSearchParams(location.search).get('sku')||''),page=ref(1)
const stores=ref<{id:string;name:string}[]>([]),warehouses=ref<{id:string;name:string}[]>([]),skus=ref<string[]>([]),issue=ref<Issue|null>(null)
const pendingRefresh=ref(false)
const {updatedAt}=useWorkspaceSnapshots(()=>{
  if(selected.value||issue.value||busy.value){pendingRefresh.value=true;status.value='数据已更新，已保留正在填写的内容；关闭操作窗口后自动更新列表。';return}
  invalidate();load()
})
watch(()=>[selected.value,issue.value,busy.value],()=>{
  if(pendingRefresh.value&&!selected.value&&!issue.value&&!busy.value){pendingRefresh.value=false;invalidate();load()}
})
function storeName(id:string,name?:string){return name||stores.value.find(s=>s.id===id)?.name||id}
const attribution=computed(()=>data.value?.attributionIssues||[])
const {page:issuePage,pageSize:issueSize,rows:issueRows,change:changeIssuePage}=usePagination(attribution)
const selectedFields=computed(()=>selected.value?.fields.map(f=>({...f,required:false}))||[])
let generation=0
function invalidate(){generation++;data.value=null;selected.value=null;issue.value=null;error.value='';status.value='';stores.value=[];warehouses.value=[];skus.value=[]}
window.addEventListener('hub-session-invalid',invalidate)
onBeforeUnmount(()=>{invalidate();window.removeEventListener('hub-session-invalid',invalidate)})
const mapping=reactive({sku:'',storeId:'',warehouseId:'',quantity:'',available:'',eta:'',reason:''})
function selectIssue(value:Issue){issue.value=value;Object.assign(mapping,{sku:value.sku||'',storeId:value.storeId==='TENANT_SHARED'?'':value.storeId,warehouseId:'',quantity:'',available:'',eta:'',reason:''})}
async function assign(){
  if(!issue.value)return
  busy.value=true;error.value=''
  try{
    await inventoryApi.attribute({issueId:issue.value.id,sourceHash:issue.value.sourceHash,sourceVersion:issue.value.sourceVersion,captureStoreId:issue.value.captureStoreId,sku:mapping.sku,storeId:mapping.storeId,warehouseId:mapping.warehouseId,quantity:mapping.quantity,...(issue.value.sourceType==='inventory'?{available:mapping.available}:{eta:new Date(mapping.eta).toISOString()}),reason:mapping.reason})
    emit('changed')
    issue.value=null;await load();if(!error.value)status.value='归属已人工确认，已重新计算；旧建议需重新分析审批。'
  }catch(e){error.value=errorText(e)}finally{busy.value=false}
}
function editFilters(){generation++;data.value=null;selected.value=null;issue.value=null;error.value='';status.value=''}
async function load(reset=false){
  if(reset)page.value=1
  busy.value=true;error.value='';status.value='';selected.value=null
  const serial=++generation
  try{
    const cfg=await inventoryApi.config()
    if(serial!==generation)return
    stores.value=cfg.stores;warehouses.value=cfg.options.warehouses;skus.value=cfg.options.skus
    const loaded=await inventoryApi.center({skus:keyword.value.trim()?[keyword.value.trim()]:[],page:page.value,pageSize:50}) as Center
    if(serial!==generation)return
    data.value={...loaded,items:loaded.items.filter(item=>item.issues.length>0)}
    if(!data.value.items.length&&page.value>1){page.value--;await load();return}
  }catch(e){if(serial===generation)error.value=errorText(e)}finally{if(serial===generation)busy.value=false}
}
async function save(payload:{values:Record<string,string|number>;reason:string}){
  if(!selected.value)return
  busy.value=true;error.value=''
  try{
    const current=selected.value, serial=generation
    await inventoryApi.complete({...payload,sku:current.sku,storeId:current.storeId,warehouseId:current.warehouseId,sourceVersion:current.sourceVersion,dateFrom:current.dateFrom,dateTo:current.dateTo,safetyDays:7})
    if(serial!==generation)return
    emit('changed')
    await load()
    if(!error.value)status.value='补录已保存，列表已按补录值重新计算。请重新进入店仓分析并审批，旧建议不能提交。'
  }catch(e){error.value=errorText(e)}finally{busy.value=false}
}
onMounted(()=>load())
</script>
<template>
  <main class="completion-center">
    <header class="module-heading"><div><h1>缺失数据补录中心</h1></div><div class="collection-time">数据更新于<br><strong>{{ timeText(updatedAt||data?.capturedAt) }}</strong></div></header>
    <p v-if="data?.freshness.status==='STALE'" class="notice">{{ data.freshness.reason }}</p>
    <form class="filters" @submit.prevent="load(true)"><label>商品货号精确查找<input v-model="keyword" :disabled="busy" @input="editFilters" placeholder="留空查看全部" /></label><button class="primary" :disabled="busy">查询缺失数据</button><span class="source-hint">按 ERP 当前数据检查缺失字段</span></form>
    <p v-if="error" role="alert" class="notice error">{{ error }}</p><p v-if="status" role="status" class="notice">{{ status }}</p>
    <div class="body"><section class="records"><div class="records-heading"><h2>待补齐记录 <small>{{ data?.pagination.totalRows||0 }} 条</small></h2><span>找到需要补齐的商品后，点击右侧“操作”填写资料</span></div>
      <div class="record-scroll"><table class="completion-table"><thead><tr><th>商品 / 货号</th><th>店铺</th><th>仓库</th><th>待补齐内容</th><th>操作</th></tr></thead><tbody><tr v-for="item in data?.items||[]" :key="item.sku+item.storeId+item.warehouseId" class="item">
        <td><strong>{{ item.productName||item.sku }}</strong><small>{{ item.sku }}</small></td><td>{{ storeName(item.storeId,item.storeName) }}</td><td>{{ item.warehouseName||'仓库归属待确认' }}</td>
        <td><span class="missing-fields">{{ item.issues.map(f=>f.label).join('、') }}</span><small>{{ item.issues.length }} 项待补齐</small></td>
        <td><button type="button" :aria-label="'操作 '+item.sku+' '+item.storeId+' '+item.warehouseId" :disabled="busy" @click="selected=item">操作</button></td>
      </tr></tbody></table></div>
      <div v-if="!busy&&data&&!data.items.length" class="complete-empty"><span>✓</span><h3>当前没有待补齐字段</h3><p>完整记录已自动隐藏；可输入商品货号查找。</p><a href="/workbench/replenishment">返回产品库存查询 →</a></div><p v-if="busy" role="status">正在检查缺失字段…</p>
      <footer><button :disabled="busy||page<=1" @click="page--;load()">上一页</button><span>第 {{ page }} 页 · 共 {{ data?.pagination.totalRows||0 }} 行</span><button :disabled="busy||!data?.pagination.hasMore" @click="page++;load()">下一页</button></footer>
    </section></div>
    <div v-if="selected" class="completion-backdrop" @click.self="!busy&&(selected=null)" @keydown.esc="!busy&&(selected=null)"><section class="editor" role="dialog" aria-modal="true" aria-label="补齐记录数据" tabindex="-1"><header><div><h2>{{ selected.productName||selected.sku }} · {{ selected.sku }}</h2><p>{{ storeName(selected.storeId,selected.storeName) }} · {{ selected.warehouseName||'仓库未知' }}</p></div><button type="button" :disabled="busy" @click="selected=null">关闭</button></header><p v-if="error" role="alert" class="notice error">{{ error }}</p><InputCompletion :key="selected.sku+selected.storeId+selected.warehouseId" :fields="selectedFields" :audit="selected.audit" :busy="busy" @save="save" /><a v-if="selected.warehouseId" :href="`?view=sku&sku=${encodeURIComponent(selected.sku)}&store=${encodeURIComponent(selected.storeId)}&warehouse=${encodeURIComponent(selected.warehouseId)}&from=${selected.dateFrom}&to=${selected.dateTo}`">按当前店仓重新分析审批 →</a></section></div>
    <section class="pending" v-if="data?.attributionIssues.length"><h2>归属待处理清单</h2><p>共享、冲突或无法对应的库存、采购和调拨记录不自动分配。请按来源编号核对实际 SKU、店铺、目的仓库、逐项数量及预计到货，再人工确认。每条来源只能确认到一个店仓；更正 ERP 后须重新采集。</p><article v-for="entry in issueRows" :key="entry.id"><strong>{{ label(entry.sourceType) }} · {{ entry.sourceId }}</strong><p>{{ entry.sku||'SKU未知' }} · {{ entry.storeId==='TENANT_SHARED'?'租户共享供应（尚未分配）':entry.storeId }} · {{ entry.warehouseName||'仓库未知' }}</p><p>{{ readable(entry.reason) }}</p><button :disabled="busy" @click="selectIssue(entry)">核对并填写归属</button></article><p v-if="!data?.attributionIssues.length">当前已采集范围内没有待处理归属记录。</p>
    <ResultPagination :page="issuePage" :page-size="issueSize" :total="attribution.length" label="归属待处理记录分页" :disabled="busy" @change="changeIssuePage" />
    <form v-if="issue" class="filters" @submit.prevent="assign"><h3>人工确认来源 {{ issue.sourceId }}</h3><label>SKU<select required v-model="mapping.sku"><option value="" disabled>请选择实际 SKU</option><option v-for="s in skus" :key="s" :value="s">{{ s }}</option></select></label><label>归属店铺<select required v-model="mapping.storeId"><option value="" disabled>请选择实际店铺</option><option v-for="s in stores.filter(s=>issue?.storeId==='TENANT_SHARED'||s.id===issue?.storeId)" :key="s.id" :value="s.id">{{ s.name }}</option></select></label><label>目的仓库<select required v-model="mapping.warehouseId"><option value="" disabled>请选择实际仓库</option><option v-for="w in warehouses" :key="w.id" :value="w.id">{{ w.name }}</option></select></label><label>{{ issue.sourceType==='inventory'?'实际总库存':'逐 SKU 在途数量' }}<input required type="number" min="0" step="any" v-model="mapping.quantity" placeholder="请填写核实数量" /></label><label v-if="issue.sourceType==='inventory'">实际可售库存<input required type="number" min="0" step="any" v-model="mapping.available" /></label><label v-else>预计到货时间（本机时区）<input required type="datetime-local" v-model="mapping.eta" /></label><label>核对依据<input required maxlength="500" v-model="mapping.reason" placeholder="填写单据和负责人确认依据" /></label><button :disabled="busy" type="submit">保存归属并重新计算</button><button type="button" @click="issue=null">取消</button></form>
    </section>
  </main>
</template>
<style scoped>
.completion-center{max-width:1800px;margin:auto;padding:18px 20px;color:#254261}header{display:flex;justify-content:space-between;gap:20px;align-items:center}h1{font-size:21px;margin:0 0 7px;color:#1d406a}h2{font-size:14px;margin:0}h2 small{font-size:13px;color:#237ee8;padding:2px 7px;background:#edf5ff;border-radius:10px;margin-left:5px}p{font-size:13px;line-height:1.65;color:#7c8da5;margin:6px 0}.collection-time{text-align:right;font-size:13px;color:#8294ac;line-height:1.8}nav{display:flex;gap:18px;margin:13px 0;font-size:13px;color:#8899b0}a{color:#287edc;font-size:13px}.filters{display:flex;flex-wrap:wrap;align-items:end;gap:14px;background:white;border:1px solid #dfe7f2;border-radius:6px;padding:14px 16px}label{display:flex;flex-direction:column;gap:6px;font-size:13px;color:#7489a4}input,select{min-height:35px;font-size:13px;padding:7px 10px;border-radius:4px}.filters button{height:35px;padding:7px 16px}.body{display:grid;grid-template-columns:minmax(0,1fr);gap:14px;margin-top:14px;align-items:start}.records,.editor,.pending{background:#fff;border:1px solid #dfe7f2;border-radius:6px;padding:16px;min-width:0}.record-scroll{overflow-x:auto;scrollbar-width:thin}.completion-backdrop{position:fixed;inset:0;background:#152e4c55;z-index:25;display:flex;align-items:center;justify-content:center;padding:28px}.editor{width:min(780px,90vw);max-height:90dvh;overflow-y:auto;scrollbar-width:thin;box-shadow:0 12px 48px #142c4e33}.editor header{align-items:flex-start;margin-bottom:12px}.editor header button{white-space:nowrap}.editor>a{display:inline-block;margin-top:14px}.records-heading{display:flex;gap:10px;align-items:center;margin-bottom:13px}.records-heading>span{font-size:13px;color:#92a0b4;margin-left:auto}.completion-table{width:100%;border-collapse:collapse;table-layout:fixed;text-align:left;font-size:13px}.completion-table th{background:#f2f6fc;color:#7c91ac;font-size:13px;font-weight:500}.completion-table th,.completion-table td{padding:11px 12px;border-bottom:1px solid #e6edf6;vertical-align:top;overflow-wrap:anywhere;line-height:1.7}.completion-table th:first-child{width:24%}.completion-table th:nth-child(2){width:20%}.completion-table th:nth-child(3){width:17%}.completion-table th:last-child{width:84px}.item strong{color:#365b87;font-size:13px;font-weight:500}.item small{display:block;font-size:13px;color:#8a9db5;margin-top:3px}.item .missing-fields{color:#b2863e;font-size:13px}.item button{padding:5px 13px;color:#237ee8;background:#f3f8ff;border-color:#d2e4fa;font-size:13px}.item:hover{background:#fbfdff}.notice{background:#f4f8ff;border:1px solid #e0eafa;padding:10px 12px;border-radius:4px}.error{background:#fff0f1;color:#a62739}footer{display:flex;justify-content:space-between;align-items:center;font-size:13px;margin-top:13px;color:#8a9bb2}footer button{padding:5px 9px}.editor>p{margin-bottom:13px}.pending{margin-top:14px}.pending article{display:flex;align-items:center;gap:14px;border-top:1px solid #e7edf6;padding:11px 0;font-size:13px}.pending article p{font-size:13px}.pending article button{margin-left:auto;white-space:nowrap}.complete-empty{text-align:center;padding:24px 15px}.complete-empty>span{display:inline-grid;place-items:center;width:36px;height:36px;background:#eaf7f1;color:#319976;border-radius:50%;font-size:20px}.complete-empty h3{font-size:14px;color:#416484;margin:10px 0 5px}.complete-empty p{font-size:13px;margin-bottom:12px}
.source-hint{align-self:center;margin-left:auto;font-size:13px;color:#8798ae}
</style>
