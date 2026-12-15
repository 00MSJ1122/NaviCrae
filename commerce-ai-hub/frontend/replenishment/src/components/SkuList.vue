<script setup lang="ts">
import {computed} from 'vue'
import ResultPagination from './ResultPagination.vue'
import {usePagination} from '../composables/usePagination'
import type { OverviewRow, SkuItem } from '../types'

const props = defineProps<{
  skus: SkuItem[]
  selected: string | null
  loading: string | null
  query: string
  warehouse: string
  warehouses: string[]
  badgeOf: (sku: string) => OverviewRow | null
}>()
const items=computed(()=>props.skus)
const {page,pageSize,rows,change}=usePagination(items)
const emit = defineEmits<{
  pick: [sku: string]
  'update:query': [value: string]
  'update:warehouse': [value: string]
}>()

const badgeClass = (view: string | undefined) => {
  if (view === 'QUALITY_BLOCKED') return 'warn'
  if (view === 'BLOCKED') return 'danger'
  if (view === 'DEGRADED') return 'degraded'
  if (view === 'READY') return 'ok'
  return 'idle'
}
</script>

<template>
  <aside class="card list">
    <h2>SKU 清单</h2>
    <div class="filters">
      <input
        :value="props.query"
        placeholder="搜索 SKU"
        @input="emit('update:query', ($event.target as HTMLInputElement).value)"
      />
      <select
        :value="props.warehouse"
        @change="emit('update:warehouse', ($event.target as HTMLSelectElement).value)"
      >
        <option value="">全部仓库</option>
        <option v-for="item in warehouses" :key="item" :value="item">{{ item }}</option>
      </select>
    </div>

    <button
      v-for="item in rows"
      :key="item.sku"
      class="row"
      :class="{ active: item.sku === selected }"
      @click="emit('pick', item.sku)"
    >
      <span class="sku mono">{{ item.sku }}</span>
      <span class="meta">
        <span>{{ item.warehouse }}</span>
        <span class="muted">可售 {{ item.available ?? '缺失' }}</span>
      </span>
      <span class="badge" :class="badgeClass(badgeOf(item.sku)?.view ?? undefined)">
        {{ badgeOf(item.sku)?.quantity ?? '—' }}
      </span>
      <span v-if="loading === item.sku" class="spin">…</span>
    </button>

    <ResultPagination v-if="skus.length" :page="page" :page-size="pageSize" :total="skus.length" label="SKU 查询分页" @change="change" />
    <p v-if="!skus.length" class="empty">没有匹配的 SKU</p>
  </aside>
</template>

<style scoped>
.list {
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow: auto;
  max-height: max(320px, calc(100vh - 250px));
  align-self: start;
}
h2 {
  font-size:13px;
  color: var(--muted);
  margin: 4px 4px 2px;
  letter-spacing: 0.08em;
}
.filters {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 4px;
}
select {
  font: inherit;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #fff;
}
.row {
  flex-shrink: 0;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  text-align: left;
  padding: 8px 10px;
  border-color: transparent;
}
.row:hover {
  border-color: var(--border);
}
.row.active {
  border-color: var(--info);
  background: color-mix(in srgb, var(--info) 8%, white);
}
.sku {
  font-size: 13px;
  font-weight: 600;
}
.meta {
  display: flex;
  flex-direction: column;
  font-size:13px;
  color: var(--muted);
  text-align: right;
  margin-left: auto;
}
.muted {
  color: var(--degraded);
}
.badge {
  min-width: 26px;
  text-align: center;
  font-size:13px;
  border-radius: 999px;
  padding: 1px 6px;
  border: 1px solid currentColor;
}
.badge.ok {
  color: var(--ok);
}
.badge.warn {
  color: var(--warn);
}
.badge.danger {
  color: var(--danger);
}
.badge.degraded,
.badge.idle {
  color: var(--degraded);
}
.spin {
  color: var(--info);
}
.empty {
  font-size:13px;
  color: var(--muted);
  text-align: center;
  margin: 12px 0;
}
</style>
