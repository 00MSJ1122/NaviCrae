<script setup lang="ts">
import { computed } from 'vue'
import type { Quality } from '../types'

const props = defineProps<{ quality: Quality | null }>()

const rate = computed(() => (props.quality?.rate !== null && props.quality?.rate !== undefined ? Number(props.quality.rate) : null))
const circumference = 2 * Math.PI * 34
const dash = computed(() => {
  if (rate.value === null) return '0 999'
  return `${Math.max(rate.value, 0) * circumference} ${circumference}`
})
const color = computed(() => {
  if (rate.value === null) return '#67758b'
  return props.quality?.blocked ? '#dc2626' : '#16a34a'
})
</script>

<template>
  <section class="card ring">
    <h3>质量门禁</h3>
    <svg viewBox="0 0 88 88" role="img" aria-label="质量合格率">
      <circle cx="44" cy="44" r="34" fill="none" stroke="#eef0f3" stroke-width="10" />
      <circle
        cx="44"
        cy="44"
        r="34"
        fill="none"
        :stroke="color"
        stroke-width="10"
        stroke-linecap="round"
        :stroke-dasharray="dash"
        transform="rotate(-90 44 44)"
      />
      <text x="44" y="48" text-anchor="middle" font-size="14" fill="#111827">
        {{ rate === null ? '不足' : `${(rate * 100).toFixed(1)}%` }}
      </text>
    </svg>
    <ul>
      <li>样本 {{ quality?.matured ?? '未知，待补齐' }} / 阈值 {{ quality?.threshold ?? '—' }}</li>
      <li>投诉 {{ quality?.complaints ?? '未知，待补齐' }}</li>
      <li>次品 {{ quality?.defective ?? '未知，待补齐' }} / 检验 {{ quality?.inspected ?? '未知，待补齐' }}</li>
      <li :class="{ bad: quality?.blocked }">
        {{ quality?.blocked ? '已冻结：不允许下单' : quality?.rate === null ? '口径未知，请核验补齐' : '未触发冻结' }}
      </li>
    </ul>
  </section>
</template>

<style scoped>
.ring {
  padding: 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}
h3 {
  font-size: 13px;
  margin: 0;
  align-self: flex-start;
}
svg {
  width: 96px;
  height: 96px;
}
ul {
  list-style: none;
  padding: 0;
  margin: 0;
  font-size:13px;
  color: var(--muted);
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
}
.bad {
  color: var(--danger);
}
</style>
