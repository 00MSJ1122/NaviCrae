<script setup lang="ts">
import {label,timeText,errorText} from './presentation'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import InventoryExplorer from './components/InventoryExplorer.vue'
import ReplenishmentQueue from './components/ReplenishmentQueue.vue'
import InputCompletion from './components/InputCompletion.vue'
import DataCompletionCenter from './components/DataCompletionCenter.vue'
import { storeToRefs } from 'pinia'
import ActionPanel from './components/ActionPanel.vue'
import AskPanel from './components/AskPanel.vue'
import ClaimList from './components/ClaimList.vue'
import ConversationList from './components/ConversationList.vue'
import DailyChart from './components/DailyChart.vue'
import KpiBar from './components/KpiBar.vue'
import MetricGrid from './components/MetricGrid.vue'
import SkuList from './components/SkuList.vue'
import StatusPill from './components/StatusPill.vue'
import { useWorkbench } from './stores/workbench'
import {useWorkspaceSnapshots} from './composables/useWorkspaceSnapshots'

const store = useWorkbench()
const {updatedAt}=useWorkspaceSnapshots(()=>{if(store.report||store.proposal)store.error='工作空间数据已更新，请核对最新库存后继续处理。'})
const standalone = !document.querySelector('.hub-shell')
const active = ref(standalone || document.body.dataset.agent === 'replenishment')
const search = ref(active.value ? location.search : '')
const params = computed(() => new URLSearchParams(search.value))
const dataView = computed(() => params.value.get('view') === 'data')
const hasDetail = computed(() => params.value.has('sku') || params.value.has('analysisId') || params.value.has('proposalId'))
const queueView = computed(() => !dataView.value && params.value.get('view') === 'sku' && !hasDetail.value)
const legacyView = computed(() => !dataView.value && hasDetail.value)
const queueVisited = ref(false)
const replenishmentQueue = ref<InstanceType<typeof ReplenishmentQueue> | null>(null)
const inventoryVisited = ref(false)
const dataVisited = ref(false)
const skuVisited = ref(false)
const inventoryExplorer = ref<InstanceType<typeof InventoryExplorer> | null>(null)
const dataKey = ref(0)
const refreshLink = computed(() => {const c=store.inventoryContext;if(!c||!selected.value)return "/workbench/replenishment";return "/workbench/replenishment?"+new URLSearchParams({view:"sku",sku:selected.value,store:c.storeId,warehouse:c.warehouseId,from:c.dateFrom,to:c.dateTo,safety:String(c.safetyDays)}).toString()})
const reviewRequired = computed(()=>proposal.value?.sourceCurrent===false||!!error.value&&!report.value&&!!store.analysisId)
const bootstrapBusy = ref(false)
let lastDataSearch: string | null = null
let lastSkuSearch: string | null = null

function inventoryChanged(origin: 'inventory' | 'data') {
  replenishmentQueue.value?.invalidate()
  lastSkuSearch = null
  skuVisited.value = false
  const generation = store.generation + 1
  store.$reset()
  store.generation = generation
  if (origin === 'data') inventoryExplorer.value?.invalidate()
  else lastDataSearch = null
}

function syncRoute() {
  active.value = standalone || document.body.dataset.agent === 'replenishment'
  if (active.value) search.value = location.search
}
const {
  selected,
  report,
  proposal,
  execution,
  busy,
  askBusy,
  error,
  state,
  loadingSku,
  overview,
  query,
  warehouse,
} = storeToRefs(store)

watch([active, search], () => {
  if (!active.value) return
  if (!queueView.value) replenishmentQueue.value?.deactivate()
  if (dataView.value) {
    if (lastDataSearch !== search.value) {
      lastDataSearch = search.value
      dataKey.value++
    }
    dataVisited.value = true
  }
  else if (queueView.value) {
    lastSkuSearch = null
    skuVisited.value = false
    queueVisited.value = true
  }
  else if (!legacyView.value) inventoryVisited.value = true
  else {
    skuVisited.value = true
    if (lastSkuSearch === search.value) return
    lastSkuSearch = search.value
    const generation = store.generation + 1
    store.$reset()
    store.generation = generation
    const currentSearch = search.value
    bootstrapBusy.value = true
    store.bootstrap().catch((err) => { if (lastSkuSearch === currentSearch) error.value = errorText(err) }).finally(() => { if (lastSkuSearch === currentSearch) bootstrapBusy.value = false })
  }
}, { immediate: true })
watch(()=>[store.analysisId,store.proposal?.id,store.report],()=>{
  if(!legacyView.value||!store.procurementDraft||!store.analysisId||!store.report)return
  const next=new URLSearchParams({analysisId:store.analysisId})
  if(store.proposal)next.set('proposalId',store.proposal.id)
  const updated='?'+next.toString()
  if(search.value===updated)return
  lastSkuSearch=updated
  history.replaceState(null,'','/workbench/replenishment'+updated)
  search.value=updated
})
onMounted(() => window.addEventListener('hub-route-change', syncRoute))
onBeforeUnmount(() => window.removeEventListener('hub-route-change', syncRoute))
</script>

<template>
  <div class="app">
    <DataCompletionCenter v-if="dataVisited" v-show="dataView" :key="dataKey" @changed="inventoryChanged('data')" />
    <InventoryExplorer v-if="inventoryVisited" v-show="!dataView && !legacyView && !queueView" ref="inventoryExplorer" :active="active && !dataView && !legacyView && !queueView" @changed="inventoryChanged('inventory')" />
    <ReplenishmentQueue v-if="queueVisited" v-show="queueView" ref="replenishmentQueue" :active="active && queueView" />
    <div v-if="skuVisited" v-show="legacyView">
    <div v-if="!store.inventoryRequired" class="sku-page-meta">数据更新于 {{ timeText(updatedAt||store.capturedAt||store.asOf) }}</div>
    <p style="margin:12px 16px"><a href="/workbench/replenishment">← 产品库存查询</a> · <a href="/workbench/replenishment?view=sku">补货清单与审批 →</a></p>
    <p v-if="report" class="analysis-mode" data-testid="replenishment-mode">{{ report.providerMode === "replay" ? "演示分析" : report.aiVerified ? "模型解释与复核已通过" : "库存与采购规则测算" }}</p>
    <div v-if="store.uncapturedSkus.length" class="banner warn">{{ store.uncapturedSkus.length }} 个已配置商品尚缺完整库存快照，已阻止生成建议（缺失不按 0 处理）：{{ store.uncapturedSkus.join('、') }}</div>
    <KpiBar v-if="!store.inventoryRequired && !store.inventoryContext && overview" :overview="overview" :as-of="store.asOf" :mode="store.mode" />

    <main class="layout" :class="{'analysis-entry-layout':store.inventoryRequired,'scoped-detail-layout':!!store.inventoryContext}">
      <SkuList
        v-if="!store.inventoryRequired && !store.inventoryContext"
        :skus="store.visibleSkus"
        :selected="selected"
        :loading="loadingSku"
        :query="query"
        :warehouse="warehouse"
        :warehouses="store.warehouses"
        :badge-of="store.badgeOf"
        @pick="store.select($event)"
        @update:query="query = $event"
        @update:warehouse="warehouse = $event"
      />

      <section class="center">
        <div v-if="error" class="banner danger">{{ errorText(error) }} <button v-if="store.inventoryContext&&selected&&reviewRequired" :disabled="busy||!!loadingSku||bootstrapBusy" @click="store.reanalyzeCurrent()">按最新资料重新测算</button><a v-else-if="store.inventoryContext&&!report" :href="refreshLink">重新查询当前商品 →</a></div>

        <article v-if="store.inventoryRequired" class="card analysis-entry">
          <p class="eyebrow">商品补货 · 业务分析</p>
          <h1>补货分析与审批</h1>
          <p>从产品库存中选择具体商品、店铺和仓库，再查看同一份数据的补货建议。</p>
          <a class="analysis-entry-link" href="/workbench/replenishment">选择商品进行分析 →</a>
          <div class="analysis-entry-steps"><div><span>01</span><h2>查询产品库存</h2><p>按产品、颜色、尺码、仓库与店铺筛选。</p></div><div><span>02</span><h2>查看商品详情</h2><p>核对库存、预测和缺失数据，发起补货分析。</p></div><div><span>03</span><h2>复核补货建议</h2><p>确认采购字段，按现有审批流程继续处理。</p></div></div>
          <p class="analysis-entry-note">已有建议编号可在右侧读取；已保存的分析也可从工作台概览继续查看。</p>
        </article>
        <article v-else-if="state === 'RUNNING' && !report" class="card skeleton">
          <div class="bar" />
          <div class="bar short" />
          <div class="blocks">
            <div v-for="n in 4" :key="n" class="block" />
          </div>
        </article>

        <template v-else-if="report?.result">
          <article class="card head">
            <div>
              <h1>{{ store.displayContext.productName||"商品补货分析" }}</h1>
              <p class="product-code">商品货号：{{ report.result.skuId }}</p>
              <p class="sub">
                {{ report.aiVerified ? '智能分析已复核' : '已按库存与采购规则计算' }} · {{ report.result.dataStatus==='READY'?'所需数据已齐全':'所需数据待补齐' }}
              </p>
            </div>
            <div class="right">
              <StatusPill :view="report.result.view" />
              <span class="sub">分析状态：{{ label(report.state) }}</span>
            </div>
          </article>

          <div v-if="report.result.view === 'BLOCKED'" class="banner warn">
            数据不全，请先补齐缺失字段并重新计算。
          </div>
          <div v-if="report.result.view === 'QUALITY_BLOCKED'" class="banner warn">
            质量风险未解除：请先完成质量核查，再处理采购。
          </div>

          <p v-if="store.inventoryContext" class="banner info">店铺：{{ store.displayContext.storeName||"当前所选店铺" }} · 仓库：{{ store.displayContext.warehouseName||"当前所选仓库" }}<br>销量统计：{{ store.inventoryContext.dateFrom }} 至 {{ store.inventoryContext.dateTo }}，本页建议仅针对该店铺和仓库。</p>
          <InputCompletion v-if="!store.inventoryContext" :fields="report.result.inputFields ?? []" :audit="report.result.manualInputAudit ?? null"
            :busy="!!loadingSku || busy || askBusy" @save="store.completeInputs($event)" />
          <MetricGrid :metrics="report.result.metrics" />

          <DailyChart :rows="report.result.daily" />

          <ClaimList
            :claims="report.result.claims"
            :gaps="report.result.gaps"
            :evidence="report.result.evidence"
            :basis="report.result.ruleBasis"
            :rules-only="report.providerMode !== 'replay' && !report.aiVerified"
          />
        </template>

        <article v-else class="card empty">请先选择商品，再查看补货建议。</article>
      </section>

      <section class="right-col">
        <ActionPanel
          :result="report?.result ?? null"
          :proposal="proposal"
          :execution="execution"
          :scoped="!!store.inventoryContext"
          :store-name="store.displayContext.storeName"
          :review-required="reviewRequired"
          :procurement-draft="store.procurementDraft"
          :busy="busy"
          :initializing="bootstrapBusy"
          @propose="store.createProposal($event)"
          @approve="store.approve($event)"
          @execute="store.execute()"
          @reconcile="store.reconcile()"
          @load-proposal="store.loadProposal($event)"
        />
        <AskPanel v-if="!store.inventoryRequired"
          :result="report?.result ?? null"
          :trace="report?.trace ?? null"
          :busy="askBusy"
          @ask="store.ask($event)"
        />
        <ConversationList v-if="!store.inventoryRequired" :rounds="store.rounds" />
      </section>
    </main>
    </div>
  </div>
</template>

<style scoped>
.app {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}
.product-code{font-size:13px;color:var(--muted);margin:6px 0}
.sub {
  font-size: 13px;
  color: var(--muted);
  display: block;
}
.layout {
  flex: 1;
  display: grid;
  grid-template-columns: 232px minmax(0, 1fr) 312px;
  gap: 12px;
  padding: 12px;
  align-items: start;
}
.layout.scoped-detail-layout{grid-template-columns:minmax(0,1fr) 330px}
.analysis-mode{margin:0 20px;font-size:13px;color:var(--muted)}
.center {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
.right-col {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.head {
  padding: 12px 14px;
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.head h1 {
  margin: 0;
  font-size: 18px;
}
.head .right {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
}
.row2 {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 176px;
  gap: 12px;
}
.banner {
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 14px;
}
.banner.danger {
  background: #fef2f2;
  color: var(--danger);
  border: 1px solid #fecaca;
}
.banner.warn {
  background: #fffbeb;
  color: var(--warn);
  border: 1px solid #fde68a;
}
.banner.info {
  background: #eff6ff;
  color: var(--info);
  border: 1px solid #bfdbfe;
}
.skeleton {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.bar {
  height: 14px;
  border-radius: 6px;
  background: linear-gradient(90deg, #eef0f3, #f8f9fb, #eef0f3);
}
.bar.short {
  width: 40%;
}
.blocks {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
}
.block {
  height: 64px;
  border-radius: 8px;
  background: #f3f4f6;
}
.empty {
  padding: 32px;
  text-align: center;
  color: var(--muted);
  font-size: 13px;
}
</style>
