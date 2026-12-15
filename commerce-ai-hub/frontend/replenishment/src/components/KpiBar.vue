<script setup lang="ts">
import type { Overview } from '../types'

defineProps<{ overview: Overview | null; asOf: string | null; mode: string }>()
</script>

<template>
  <section class="kpi card">
    <div class="cell">
      <span>待补 SKU</span>
      <strong>{{ overview?.needAction ?? '—' }}</strong>
    </div>
    <div class="cell">
      <span>阻断</span>
      <strong class="danger">{{ overview?.blocked ?? '—' }}</strong>
    </div>
    <div class="cell">
      <span>质量冻结</span>
      <strong class="warn">{{ overview?.qualityBlocked ?? '—' }}</strong>
    </div>
    <div class="cell">
      <span>建议金额</span>
      <strong>{{ overview?.suggestedAmount ?? '—' }}</strong>
    </div>
    <div class="cell">
      <span>模型</span>
      <strong class="mono">{{ overview?.provider ?? '—' }}</strong>
    </div>
    <div class="cell">
      <span>模式</span>
      <strong class="mono">{{ mode }}</strong>
    </div>
  </section>
</template>

<style scoped>
.kpi {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 8px;
  padding: 8px 12px;
}
.cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.cell span {
  font-size:13px;
  color: var(--muted);
}
.cell strong {
  font-size: 14px;
  font-variant-numeric: tabular-nums;
}
.danger {
  color: var(--danger);
}
.warn {
  color: var(--warn);
}
</style>
