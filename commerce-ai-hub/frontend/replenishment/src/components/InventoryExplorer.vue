<script setup lang="ts">
import {computed,onMounted,onBeforeUnmount,reactive,ref,watch} from 'vue'
import {inventoryApi,InventoryFailure} from '../inventoryApi'
import type {InventoryConfig,InventoryQuery,InventoryResult,InventoryRow,QuickTag} from '../inventoryTypes'
import {riskLabel} from '../inventoryTypes'
import InventoryPicker from './InventoryPicker.vue'
import {label,readable,timeText,errorText,inventoryNotices} from '../presentation'
import InventoryTree from './InventoryTree.vue'
import InventoryDetail from './InventoryDetail.vue'
import {useWorkspaceSnapshots} from '../composables/useWorkspaceSnapshots'
const emit=defineEmits<{changed:[]}>()
const props=withDefaults(defineProps<{active?:boolean}>(),{active:true})
const config=ref<InventoryConfig|null>(null),result=ref<InventoryResult|null>(null),selected=ref<InventoryRow|null>(null)
const resultNotices=computed(()=>inventoryNotices(result.value?.source.notices))
const expanded=ref(false),treeKey=ref(0)
function foldAll(open:boolean){expanded.value=open;treeKey.value++}
const busy=ref(false),status=ref(''),error=ref('')
let generation=0,mounted=false
const query=reactive<InventoryQuery>({productIds:[],productName:'',skus:[],colors:[],sizes:[],warehouseIds:[],storeIds:[],dateFrom:'',dateTo:'',forecastDays:30,safetyDays:7,leadDaysOverride:null,groupBy:'product',riskOnly:false,page:1,pageSize:50})
const {updatedAt}=useWorkspaceSnapshots(()=>{invalidate();foldAll(false);if(props.active)activate()})
function invalidate(){generation++;result.value=null;selected.value=null;busy.value=false;status.value='';error.value=''}
watch(query,invalidate,{deep:true,flush:'sync'})
window.addEventListener('hub-session-invalid',invalidate)
onBeforeUnmount(()=>{invalidate();window.removeEventListener('hub-session-invalid',invalidate)})
async function activate(){
  if(!props.active||busy.value)return
  const token=generation
  try{
    const c=await inventoryApi.config()
    if(token!==generation||!props.active)return
    const defaults=!config.value||(query.dateFrom===config.value.defaultDateFrom&&query.dateTo===config.value.defaultDateTo)
    config.value=c
    if(defaults){query.dateFrom=c.defaultDateFrom;query.dateTo=c.defaultDateTo}
    if(!c.mappingRequired)await run(query.page)
  }catch(e){if(token===generation)error.value=errorText(e)}
}
onMounted(()=>{mounted=true;activate()})
watch(()=>props.active,value=>{if(!mounted)return;if(value)activate();else{generation++;busy.value=false;selected.value=null;status.value='';foldAll(false)}})
defineExpose({invalidate})
function validate(){
  if(config.value?.mappingRequired)throw new Error('请先在自有 ERP 录入店铺并保存 Agent 连接映射')
  const days=(Date.parse(query.dateTo)-Date.parse(query.dateFrom))/86400000+1
  if(!Number.isFinite(days)||days<1||days>365)throw new Error('销售日期范围须为 1—365 天（包含开始和结束日期）')
  if(!Number.isInteger(query.forecastDays)||query.forecastDays<1||query.forecastDays>90)throw new Error('预测天数须为 1—90')
  if(!Number.isInteger(query.safetyDays)||query.safetyDays<0||query.safetyDays>30)throw new Error('安全天数须为 0—30')
  if(query.leadDaysOverride!==null&&(!Number.isInteger(query.leadDaysOverride)||query.leadDaysOverride<0))throw new Error('采购交期请填写 0 或正整数；留空时使用商品资料中的交期')
}
async function run(page=1,refresh=false){
  query.page=page
  invalidate()
  const token=generation
  try{
    validate();busy.value=true;status.value=refresh?'正在读取最新库存…':'正在加载已保存的库存…'
    foldAll(false)
    const request=JSON.parse(JSON.stringify(query)) as InventoryQuery
    async function capture(){
      if(token!==generation)return
      status.value='正在只读采集 ERP 库存与所选期间销量，最多约 180 秒，请稍候。'
      await inventoryApi.capture({dateFrom:request.dateFrom,dateTo:request.dateTo,storeIds:request.storeIds})
      emit('changed')
      if(token!==generation)return
      const c=await inventoryApi.config()
      if(token===generation)config.value=c
    }
    const selectedStores=request.storeIds.length?request.storeIds:(config.value?.stores.map(s=>s.id)||[])
    const missing=config.value?.captureRequiredStoreIds
    const requiresCapture=missing?selectedStores.some(s=>missing.includes(s)):config.value?.captureRequired
    if(refresh&&config.value?.sourceMode==='erp-readonly'||requiresCapture)await capture()
    if(token!==generation)return
    let data:InventoryResult
    try{data=await inventoryApi.query(request)}catch(e){
      if(!(e instanceof InventoryFailure)||!['INVENTORY_CAPTURE_REQUIRED','INVENTORY_WINDOW_CAPTURE_REQUIRED'].includes(e.code))throw e
      await capture();if(token!==generation)return;data=await inventoryApi.query(request)
    }
    if(token===generation){result.value=data;status.value=''}
  }catch(e){if(token===generation){error.value=errorText(e);status.value=''}}finally{if(token===generation)busy.value=false}
}
const more=ref(false)
const tagGroups=computed(()=>{
  if(!config.value)return []
  const c=config.value, tags=c.options.quickTags
  return [
    {key:'productIds' as const,label:'产品',items:tags?.products||c.options.products},
    {key:'colors' as const,label:'颜色',items:tags?.colors||c.options.colors.map(id=>({id,name:id}))},
    {key:'sizes' as const,label:'尺码',items:tags?.sizes||c.options.sizes.map(id=>({id,name:id}))},
    {key:'warehouseIds' as const,label:'仓库',items:tags?.warehouses||c.options.warehouses},
  ].map(g=>({...g,items:g.items.slice(0,10) as QuickTag[]}))
})
function toggleTag(key:'productIds'|'colors'|'sizes'|'warehouseIds',id:string){query[key]=query[key].includes(id)?query[key].filter(x=>x!==id):[...query[key],id]}
function resetFilters(){Object.assign(query,{productIds:[],productName:'',skus:[],colors:[],sizes:[],warehouseIds:[],storeIds:[],dateFrom:config.value?.defaultDateFrom||'',dateTo:config.value?.defaultDateTo||'',forecastDays:30,safetyDays:7,leadDaysOverride:null,groupBy:'product',riskOnly:false,page:1,pageSize:50});document.querySelectorAll('.inventory-picker[open]').forEach(el=>el.removeAttribute('open'))}
</script>
<template>
  <main class="inventory-explorer">
    <header class="heading"><div><h1>产品库存与补货查询</h1><p>按产品、颜色、尺码和仓库分组查看库存，展开后查看店仓明细。</p></div><div class="heading-right"><div class="risk-legend"><span><i class="danger-dot"></i>危险库存</span><span><i class="warning-dot"></i>建议补货</span></div><small>数据更新于 {{ timeText(updatedAt||result?.source.capturedAt||config?.capturedAt) }}</small></div></header>
    <p v-if="(result?.source.freshness||config?.freshness)?.status==='STALE'" class="message">{{ readable((result?.source.freshness||config?.freshness)?.reason) }}</p>
    <p v-if="config?.mappingRequired" class="message">尚未建立自有 ERP 店铺映射。<a :href="config.erpManageUrl" target="_blank" rel="noopener">打开 ERP 数据维护 →</a></p>
    <section v-if="config&&!config.mappingRequired" class="quick-tags"><div class="section-heading"><h2>快捷标签 <small>点击多选，每类最多展示 10 个</small></h2><span>数字为商品规格数；点击「查询库存」后更新明细</span></div>
      <div v-for="group in tagGroups" :key="group.key" class="tag-row" :class="{'warehouse-tags':group.key==='warehouseIds'}"><strong>{{ group.label }}</strong><div class="tag-list"><button v-for="tag in group.items" :key="tag.id" type="button" :class="{selected:query[group.key].includes(tag.id)}" :aria-pressed="query[group.key].includes(tag.id)" @click="toggleTag(group.key,tag.id)"><span>{{ tag.name }}</span><small v-if="tag.count!==undefined">{{ tag.count }}</small></button><span v-if="!group.items.length" class="no-tags">尚无可用标签，请先读取数据</span></div></div>
    </section>
    <form class="filters" @submit.prevent="run(1)" v-if="config&&!config.mappingRequired">
      <div class="filter-grid"><label class="keyword">商品查询（货号或名称）<input id="inventory-name" v-model="query.productName" placeholder="输入商品货号或产品名称" /></label>
        <InventoryPicker id="inventory-products" title="产品" :options="config.options.products" v-model="query.productIds" />
        <InventoryPicker id="inventory-colors" title="颜色" :options="config.options.colors.map(id=>({id,name:id}))" v-model="query.colors" />
        <InventoryPicker id="inventory-sizes" title="尺码" :options="config.options.sizes.map(id=>({id,name:id}))" v-model="query.sizes" />
        <InventoryPicker id="inventory-warehouses" title="仓库" :options="config.options.warehouses" v-model="query.warehouseIds" />
      </div>
      <div class="filter-bottom"><div class="date-range"><label>销售 / 损耗开始<input id="inventory-date-from" type="date" v-model="query.dateFrom" required /></label><span>至</span><label>销售 / 损耗结束<input id="inventory-date-to" type="date" v-model="query.dateTo" required /></label></div><InventoryPicker id="inventory-stores" title="店铺" :options="config.stores" v-model="query.storeIds" /><label class="check"><input id="inventory-risk" type="checkbox" v-model="query.riskOnly" />仅看风险</label><button class="primary" type="submit" :disabled="busy">{{ busy?'读取中…':'查询库存' }}</button><button type="button" @click="resetFilters" :disabled="busy">重置</button><button class="more-button" type="button" :aria-expanded="more" @click="more=!more">{{ more?'收起设置':'更多设置' }} ⌄</button></div>
      <div v-if="more" class="advanced-grid"><InventoryPicker id="inventory-skus" title="精确商品货号" :options="config.options.skus.map(id=>({id,name:id}))" v-model="query.skus" /><label>预测天数<input id="inventory-forecast" type="number" min="1" max="90" v-model.number="query.forecastDays" required /></label><label>安全天数<input id="inventory-safety" type="number" min="0" max="30" v-model.number="query.safetyDays" required /></label><label>采购交期（留空采用来源）<input id="inventory-lead" type="number" min="0" :value="query.leadDaysOverride??''" @input="query.leadDaysOverride=($event.target as HTMLInputElement).value===''?null:Number(($event.target as HTMLInputElement).value)" /></label><label>每页行数<select id="inventory-page-size" v-model.number="query.pageSize"><option v-for="size in [1,25,50,100,200]" :key="size" :value="size">{{ size }}</option></select></label><button id="inventory-refresh" type="button" :disabled="busy" @click="run(1,true)">重新读取最新数据</button><p>日期包含开始和结束日期，最多 365 天。预测参考历史日均销量；同类标签可多选，所选条件同时生效。</p></div>
    </form>
    <div v-if="status" role="status" class="message">{{ status }}</div><div v-if="error" role="alert" class="message error">{{ error }}</div>
    <section v-if="result" data-testid="inventory-results" class="results">
      <div class="result-toolbar"><h2>库存明细 <small>共 {{ result.pagination.totalRows }} 行 · {{ result.pagination.totalSkus }} 个商品规格</small></h2><div class="risk-counts"><span v-for="(count,level) in result.summary.riskCounts" :key="level">{{ riskLabel[level] }} {{ count }}</span></div><button type="button" @click="foldAll(true)">展开全部</button><button type="button" @click="foldAll(false)">收起全部</button></div>
      <InventoryTree v-if="result.rows.length" :key="treeKey" :expanded="expanded" :rows="result.rows" :group-by="query.groupBy" @pick="selected=$event" /><p v-else class="empty">当前筛选没有匹配行，请调整条件。</p>
      <details class="coverage"><summary>查看数据来源与缺失说明</summary><div><span v-for="(c,name) in result.source.resources" :key="name" :class="{partial:c.coverage!=='COMPLETE'||c.status!=='AVAILABLE'}">{{ label(name) }}：{{ c.status==='AVAILABLE'&&c.coverage==='COMPLETE'?'已齐全':'请核对资料' }} {{ readable(c.reason) }}　</span><p v-for="notice in resultNotices" :key="notice">{{ readable(notice) }}</p><p>每行对应一个商品规格与店仓，分组数量仅汇总本页。未知保持未知，数量按该行来源单位展示。</p></div></details>
      <footer id="inventory-pagination"><span>匹配 {{ result.pagination.totalRows }} 行 / {{ result.pagination.totalSkus }} 个商品规格 · 本页 {{ result.rows.length }} 行 · 第 {{ result.pagination.page }} / {{ Math.max(1,Math.ceil(result.pagination.totalRows/result.pagination.pageSize)) }} 页</span><button :disabled="busy||result.pagination.page<=1" @click="run(result.pagination.page-1)">上一页</button><button :disabled="busy||!result.pagination.hasMore" @click="run(result.pagination.page+1)">下一页</button></footer>
    </section>
    <div v-else-if="config&&!busy&&!error" class="empty">选择标签或筛选条件，点击「查询库存」查看结果。</div>
    <InventoryDetail v-if="selected&&result" :row="selected" :result="result" :safety-days="query.safetyDays" @close="selected=null" />
  </main>
</template>
<style scoped>
.inventory-explorer{padding:18px 20px;max-width:1800px;margin:auto;color:#223b59}.heading{display:flex;justify-content:space-between;align-items:center;gap:20px;border-left:3px solid #237ee8;padding:12px 17px;background:white;border-radius:6px;border-top:1px solid #e3eaf4;border-bottom:1px solid #e3eaf4;border-right:1px solid #e3eaf4}.heading h1{font-size:21px;margin:0 0 7px;color:#193c65}.heading p{margin:0;font-size:13px;color:#7889a0}.heading-right{text-align:right;white-space:nowrap}.heading-right>small{color:#7a8aa0;font-size:13px}.risk-legend{display:flex;gap:18px;justify-content:flex-end;font-size:13px;color:#687d98;margin-bottom:9px}.risk-legend i{display:inline-block;width:7px;height:7px;border-radius:2px;margin-right:5px}.danger-dot{background:#ee5864}.warning-dot{background:#f2a01f}.quick-tags,.filters,.results{background:#fff;border:1px solid #dfe7f2;border-radius:6px;padding:16px 18px;margin-top:12px;box-shadow:0 2px 8px #1f3f6b04}.section-heading{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}h2{font-size:13px;margin:0;color:#2b4565}h2 small{font-size:13px;font-weight:400;color:#8b99ae;margin-left:6px}.section-heading>span{font-size:13px;color:#8a98ac}.tag-row{display:flex;gap:14px;align-items:flex-start;padding:10px 0;border-bottom:1px dashed #e6ebf3}.tag-row:last-child{border-bottom:0;padding-bottom:0}.tag-row>strong{width:48px;flex-shrink:0;font-size:13px;color:#536983;padding-top:6px}.tag-list{display:flex;flex-wrap:wrap;gap:7px;min-width:0}.tag-list button{display:flex;align-items:center;flex-wrap:wrap;gap:6px;border:1px solid #dbe5f2;border-radius:18px;background:#fafcff;padding:5px 12px;color:#526985;font-size:13px;line-height:1.4}.tag-list button:hover,.tag-list button.selected{background:#edf5ff;border-color:#83b8f8;color:#1a75db}.tag-list small{font-size:13px;color:#596f89}.warehouse-tags .tag-list{flex:1;flex-wrap:nowrap;overflow-x:auto;padding-bottom:2px;scrollbar-width:thin}.warehouse-tags .tag-list button{flex:0 0 auto;flex-wrap:nowrap;width:auto;min-width:0;white-space:nowrap}.no-tags{color:#9aa7b8;font-size:13px;padding:6px 0}.filter-grid{display:grid;grid-template-columns:1.7fr 1.2fr .85fr .8fr 1.35fr;gap:12px}label{display:flex;flex-direction:column;gap:7px;font-size:13px;color:#566a83;font-weight:400}input,select{width:100%;min-height:36px;font-size:13px;border:1px solid #dce5f0;border-radius:5px;background:#f9fbfe;color:#29415f;padding:7px 11px}.filter-bottom{display:flex;align-items:end;gap:10px;margin-top:14px}.date-range{display:flex;gap:10px;align-items:end}.date-range>span{padding-bottom:9px;color:#9ca9ba}.date-range input{width:156px}.filter-bottom>.picker-field{width:190px}.filter-bottom button{height:36px;min-width:60px;padding:7px 14px}.filter-bottom .check{margin:0 8px 9px;flex-direction:row;align-items:center;white-space:nowrap;font-size:13px}.check input{width:13px;min-height:13px;height:13px;accent-color:#237ee8;margin:0}.filter-bottom .more-button{margin-left:auto;border:0;color:#506b88;padding-right:0;background:none}.advanced-grid{display:grid;grid-template-columns:1.3fr .75fr .75fr 1.3fr .7fr;gap:12px;border-top:1px dashed #e2e9f3;padding-top:14px;margin-top:14px}.advanced-grid>button{align-self:end}.advanced-grid>p{grid-column:span 5;font-size:13px;color:#8c9aaf;margin:5px 0;align-self:center}.message{padding:9px 12px;border:1px solid #e4ebf6;background:#f6f9ff;color:#7085a2;font-size:13px;border-radius:4px;margin:10px 0 0}.message.error{background:#fff1f2;color:#b23a4d;border-color:#f5d7df}.result-toolbar{display:flex;align-items:center;gap:8px;padding:0 0 12px;border-bottom:1px solid #e7edf5}.risk-counts{display:flex;gap:12px;flex:1;justify-content:flex-end;font-size:13px;color:#8193ad}.result-toolbar>button{padding:5px 8px;font-size:13px}.coverage{font-size:13px;color:#7e90a9;border-top:1px solid #e7edf5;margin-top:12px;padding-top:12px}.coverage summary{cursor:pointer}.coverage>div{padding-top:8px;line-height:1.8}.coverage p{margin:4px 0}.partial{color:#b18948}footer{display:flex;align-items:center;gap:8px;border-top:1px solid #e8edf5;padding-top:12px;margin-top:12px;font-size:13px;color:#8292a8}footer span{margin-right:auto}footer button{padding:6px 10px}.empty{text-align:center;padding:24px 10px;color:#8b9bb1;font-size:13px}@media(min-width:1600px){.inventory-explorer{padding:20px 24px}.tag-list button{padding:6px 14px}.filter-grid{gap:16px}.quick-tags,.filters,.results{padding:17px 20px}}
</style>
