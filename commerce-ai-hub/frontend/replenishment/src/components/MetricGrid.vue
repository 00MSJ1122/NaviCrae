<script setup lang="ts">
import type { Metric } from '../types'
import {label} from '../presentation'
import {compactNumber,numberText} from '../numberFormat'
defineProps<{ metrics: Metric[] }>()
const isRatio = (metric:Metric) => ['ratio','比率'].includes(metric.unit)
const valueText = (metric:Metric) => isRatio(metric) && metric.value !== null ? numberText(Number(metric.value)*100)+'%' : compactNumber(metric.value)
</script>
<template>
  <section class="grid" aria-label="补货测算指标">
    <article v-for="metric in metrics" :key="metric.code" class="metric card">
      <header><span>{{ metric.code==='replenishment.coverageDays'?'目标覆盖周期':metric.label }}</span><span class="unit">{{ isRatio(metric)?'':label(metric.unit) }}</span></header>
      <strong :title="numberText(metric.value,6)">{{ valueText(metric) }}</strong>
    </article>
  </section>
</template>
<style scoped>
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.metric{padding:12px;display:flex;flex-direction:column;gap:7px;min-width:0}header{display:flex;justify-content:space-between;gap:4px;font-size:13px;color:var(--muted)}.unit{font-size:13px;white-space:nowrap}strong{font-size:clamp(18px,1.65vw,25px);font-variant-numeric:tabular-nums;overflow-wrap:anywhere;line-height:1.3;color:#214f80}
</style>
