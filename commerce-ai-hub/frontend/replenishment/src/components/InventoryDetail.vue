<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import ResultPagination from './ResultPagination.vue'
import {usePagination} from '../composables/usePagination'
import type { InventoryRow, InventoryResult } from '../inventoryTypes'
import {label,readable} from '../presentation'
import {numberText} from '../numberFormat'
import {metricText,riskLabel} from '../inventoryTypes'
const props=defineProps<{row:InventoryRow;result:InventoryResult;safetyDays:number}>()
const contextRow=ref<InventoryRow|null>(null)
watch(()=>props.row,()=>{contextRow.value=null})
const current=computed(()=>contextRow.value||props.row)
const others=computed(()=>[...props.result.rows,...props.result.relatedRows].filter((r,i,all)=>r.sku===current.value.sku&&r.id!==current.value.id&&all.findIndex(x=>x.id===r.id)===i))
const {page:otherPage,pageSize:otherSize,rows:otherRows,change:changeOtherPage}=usePagination(others)
function analysisLink(){const r=current.value;const q=new URLSearchParams({view:'sku',sku:r.sku,store:r.storeId,warehouse:r.warehouseId||'',from:props.result.source.salesWindow.fromDate,to:props.result.source.salesWindow.toDate,safety:String(props.safetyDays)});return '?'+q.toString()}
function metricValue(key:string,metric:InventoryRow['metrics'][string]){
  if(metric.value!==null&&metric.unit==='ratio'&&key!=='turnover')return numberText(Number(metric.value)*100,2)+'%'
  return metricText(metric,key==='coverDays'?1:4)
}
function metricUnit(key:string,metric:InventoryRow['metrics'][string]){
  if(metric.value===null||metric.unit==='date'||(metric.unit==='ratio'&&key!=='turnover'))return ''
  return key==='turnover'?'次':key==='dailyDemand'?'件/天':label(metric.unit)
}
const activeMetric=ref<string|null>(null)
watch(current,()=>{activeMetric.value=null})
defineEmits<{close:[]}>()
</script>
<template>
  <div class="detail-backdrop" @click.self="$emit('close')">
    <section role="dialog" aria-modal="true" aria-label="库存行详情" class="detail" data-testid="inventory-detail">
      <header><div><h2>{{ current.productName||'未知产品' }} · {{ current.sku }}</h2><p>{{ current.color||'未知颜色' }} / {{ current.size||'未知尺码' }} · {{ current.warehouseName||'仓库名称待确认' }} · {{ current.storeName||"当前授权店铺" }}</p></div><button @click="$emit('close')">关闭详情</button></header>
      <button v-if="contextRow" @click="contextRow=null">返回主查询行详情</button>
      <p class="notice risk-notice">{{ riskLabel[current.riskLevel] }} · 请结合实际库存和交期核对，下单前仍需审批。</p>
      <p>供应商：{{ current.supplierName||'未知，需补充来源' }} · 来源单价：{{ current.unitCost??'未知' }} · 币种：{{ label(current.currency,'币种待确认') }}</p>
      <p><a v-if="current.warehouseId" :href="analysisLink()">查看该店铺和仓库的补货建议 →</a> · <a href="?view=data">补齐未知数据 →</a></p>
      <p v-for="advice in current.advice" :key="advice" class="notice">{{ readable(advice) }}</p>
      <p>风险提示：{{ current.riskCodes.map(code=>label(code,'待核实风险')).join(' · ')||'未发现明确风险' }}</p>
      <p v-if="current.riskCodes.includes('ORDER_OVERDUE')" class="notice">下单窗口已逾期：最迟下单日早于库存观察日，建议立即核验交期与缺货风险。</p>
      <p v-if="current.riskCodes.includes('QUALITY_BLOCKED')" class="notice">质量阻断尚未解除，建议数量不能作为可执行采购量。</p>
      <div class="metric-heading"><h3>库存与补货指标</h3><small>点击指标查看怎么算的、数据来自哪里</small></div>
      <div class="metrics"><button v-for="(metric,key) in current.metrics" :key="key" class="metric" :class="{active:activeMetric===key}" :aria-expanded="activeMetric===key" @click="activeMetric=activeMetric===key?null:key">
        <div class="metric-label"><span>{{ result.metricDefinitions[key]?.label||label(key) }}</span><em v-if="metric.status!=='ESTIMATED'" :class="{unknown:metric.status!=='KNOWN'&&metric.status!=='NOT_APPLICABLE'}">{{ label(metric.status) }}</em></div>
        <strong>{{ metricValue(String(key),metric) }} <small>{{ metricUnit(String(key),metric) }}</small></strong>
      </button></div>
      <section v-if="activeMetric" class="metric-explanation"><h4>{{ result.metricDefinitions[activeMetric]?.label||label(activeMetric) }} · 计算口径</h4><p>{{ readable(result.metricDefinitions[activeMetric]?.formula) }}</p><p v-if="current.metrics[activeMetric]?.reason">{{ readable(current.metrics[activeMetric]?.reason) }}</p><small>{{ current.metrics[activeMetric]?.sourceRefs.length?'已关联 '+current.metrics[activeMetric]?.sourceRefs.length+' 条来源记录':'暂无可用来源记录' }}</small></section>
      <details class="source-details"><summary>查看数据缺失原因</summary><p v-for="gap in current.gaps" :key="gap">{{ readable(gap) }}</p>
      <ul><li v-for="(coverage,name) in current.sourceCoverage" :key="name">{{ label(name) }} · {{ label(coverage.status) }} · {{ label(coverage.coverage) }} {{ readable(coverage.reason) }}</li></ul>
      </details>
      <h3>其他仓库参考（各仓库单独计算）</h3>
      <div v-for="related in otherRows" :key="related.id" class="context">
        {{ related.sku }} · {{ related.warehouseName||related.warehouseId||'未知仓库' }} · {{ related.storeName||related.storeId }} · 库存 {{ metricText(related.metrics.stock) }} / 可用 {{ metricText(related.metrics.available) }} · {{ riskLabel[related.riskLevel] }}
        <button :aria-label="`查看其他仓完整详情 ${related.sku} ${related.warehouseId} ${related.storeId}`" @click="contextRow=related">查看完整详情</button>
      </div>
      <ResultPagination v-if="others.length" :page="otherPage" :page-size="otherSize" :total="others.length" label="其他仓库参考分页" @change="changeOtherPage" />
      <p v-if="!others.length">当前已选授权门店范围内无其他仓库参考行。</p>
      <h3>采购、到货与库存记录</h3>
      <a :href="`/workbench/operations?agent=supply&store=${encodeURIComponent(current.storeId)}`">查看该店铺的供应运营记录</a>

    </section>
  </div>
</template>
<style scoped>
.detail-backdrop{position:fixed;inset:0;background:#12233866;z-index:20;display:flex;justify-content:flex-end}.detail{width:min(100%,1000px);height:100%;overflow:auto;background:#fff;padding:24px;box-shadow:-12px 0 40px #172f4333}header{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}header h2{margin-top:0}.detail p{font-size:13px;line-height:1.6;color:#526075}.notice{background:#fff8e5;padding:12px;border-radius:8px}.metric-heading{display:flex;align-items:center;justify-content:space-between;margin:18px 0 10px}.metric-heading h3{margin:0;font-size:14px}.metric-heading small{font-size:13px;color:#596f89}.metrics{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:0;border:1px solid #e1e9f3;border-radius:6px;overflow:hidden}.metric{position:relative;text-align:left;background:#fff;border:0;border-right:1px solid #e7edf5;border-bottom:1px solid #e7edf5;border-radius:0;padding:8px 9px;margin:0;overflow-wrap:anywhere;min-height:66px}.metric:hover,.metric.active{background:#f1f7ff}.metric-label{display:flex;align-items:start;justify-content:space-between;gap:5px;line-height:1.4}.metric-label>span{font-size:13px;color:#506b88}.metric-label em{flex-shrink:0}.metric strong{display:block;font-size:16px;font-weight:500;margin-top:5px;color:#244f7b;line-height:1.5}.metric strong small{font-size:13px;color:#596f89;font-weight:400}.metric-reason{display:block;font-size:13px;color:#596f89;line-height:1.5;margin-top:4px}.metric em{position:static;display:block;margin-top:0;font-style:normal;font-size:13px;color:#709b8f}.metric em.unknown{color:#b08b4a}.metric-explanation{background:#f4f8fe;border:1px solid #dfe9f7;padding:12px;margin-top:10px;border-radius:5px}.metric-explanation h4{font-size:13px;margin:0}.metric-explanation p{margin:5px 0}.metric-explanation small{font-size:13px;color:#596f89}.source-details{margin:16px 0;font-size:13px;color:#506b88}.source-details summary{cursor:pointer}.risk-notice{margin:12px 0;padding:9px 12px}.context{background:#f1f5f9;padding:12px;margin:8px 0}li{font-size:13px;line-height:1.8}a{color:#1c5cbc}
</style>
