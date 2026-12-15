<script setup lang="ts">
const props = defineProps<{ view?: string | null; state?: string | null }>()

const map: Record<string, { text: string; cls: string }> = {
  READY: { text: '可以继续处理', cls: 'ok' },
  QUALITY_BLOCKED: { text: '请先核查质量', cls: 'warn' },
  BLOCKED: { text: '请先补齐数据', cls: 'danger' },
  DEGRADED: { text: '规则测算 · 待人工复核', cls: 'degraded' },
  RUNNING: { text: '计算中', cls: 'info' },
  SUCCEEDED: { text: '完成', cls: 'ok' },
  FAILED: { text: '失败', cls: 'danger' },
}

const label = () => {
  const key = props.view ?? props.state ?? ''
  return map[key] ?? { text: '待处理', cls: 'degraded' }
}
</script>

<template>
  <span class="pill" :class="label().cls">
    <span class="dot" />
    {{ label().text }}
  </span>
</template>

<style scoped>
.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 999px;
  font-size:13px;
  border: 1px solid currentColor;
  background: color-mix(in srgb, currentColor 10%, white);
}
.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
.ok {
  color: #16a34a;
}
.warn {
  color: #d97706;
}
.danger {
  color: #dc2626;
}
.degraded {
  color: #84601d;
}
.info {
  color: #2563eb;
}
</style>
