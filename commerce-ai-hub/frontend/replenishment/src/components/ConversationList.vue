<script setup lang="ts">
import {computed} from 'vue'
import ResultPagination from './ResultPagination.vue'
import {usePagination} from '../composables/usePagination'
import type { TaskBrief } from '../types'

const props = defineProps<{ rounds: TaskBrief[] }>()

const items=computed(()=>props.rounds)
const {page,pageSize,offset,rows,change}=usePagination(items,5)
const label = (round: TaskBrief, index: number) =>
  round.question ? `追问「${round.question}」` : index === 0 ? '首次分析' : `第 ${index + 1} 轮`

const delta = (round: TaskBrief, index: number) => {
  const prev = props.rounds[index - 1]
  if (index === 0 || !prev || prev.elapsedMs === null || round.elapsedMs === null) return null
  return round.elapsedMs - prev.elapsedMs
}

const stateClass = (state: string) => {
  if (state === 'SUCCEEDED') return 'ok'
  if (state === 'BLOCKED') return 'warn'
  if (state === 'FAILED') return 'danger'
  return 'degraded'
}
</script>

<template>
  <section class="card conv">
    <header>
      <h2>对话记录</h2>
      <span class="sub mono">{{ rounds.length }} 轮</span>
    </header>
    <ol v-if="rounds.length">
      <li v-for="(round, index) in rows" :key="round.id">
        <span class="idx mono">#{{ offset + index + 1 }}</span>
        <div class="body">
          <p class="q">{{ label(round, offset + index) }}</p>
          <p class="meta">
            <span class="tag" :class="stateClass(round.state)">{{ ({SUCCEEDED:'已完成',BLOCKED:'待核对',FAILED:'处理失败',RUNNING:'处理中',PENDING:'等待处理'} as Record<string,string>)[round.state]||'待核对' }}</span>
            <span v-if="round.elapsedMs!==null" class="ms">用时 {{ Math.max(1,Math.round(round.elapsedMs/1000)) }} 秒</span>
            <span v-if="delta(round, offset + index) !== null" class="mono diff">
              较上次{{ delta(round, offset + index)! >= 0 ? '增加' : '减少' }} {{ Math.abs(Math.round(delta(round, offset + index)!/1000)) }} 秒
            </span>
          </p>
        </div>
      </li>
    </ol>
    <p v-else class="sub">还没有轮次。</p>
    <ResultPagination v-if="rounds.length" :page="page" :page-size="pageSize" :total="rounds.length" label="对话记录分页" @change="change" />
  </section>
</template>

<style scoped>
.conv {
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
}
h2 {
  font-size:13px;
  color: var(--muted);
  letter-spacing: 0.08em;
  margin: 0;
}
ol {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 220px;
  overflow: auto;
}
li {
  display: flex;
  gap: 8px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.idx {
  color: var(--muted);
  font-size:13px;
}
.body {
  flex: 1;
  min-width: 0;
}
.q {
  margin: 0;
  font-size:13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meta {
  margin: 2px 0 0;
  display: flex;
  gap: 8px;
  align-items: center;
  font-size:13px;
  color: var(--muted);
}
.tag {
  border: 1px solid currentColor;
  border-radius: 999px;
  padding: 0 6px;
}
.tag.ok {
  color: var(--ok);
}
.tag.warn {
  color: var(--warn);
}
.tag.danger {
  color: var(--danger);
}
.tag.degraded {
  color: var(--degraded);
}
.ms {
  color: var(--text);
}
.diff {
  color: var(--muted);
}
</style>
