<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {readable,timeText} from '../presentation'
import type { InputField, ManualInputAudit } from '../types'

const props = defineProps<{ fields: InputField[]; audit: ManualInputAudit | null; busy: boolean }>()
const emit = defineEmits<{ save: [payload: { values: Record<string, string | number>; reason: string }] }>()
const values = ref<Record<string, string | number>>({})
const reason = ref('')
const pending = computed(() => props.fields.filter(field => field.status !== 'READY'))
watch(() => props.fields, () => { values.value = {}; reason.value = '' })
const canSave = computed(() => reason.value.trim() && pending.value.some(f => String(values.value[f.key] ?? '').trim()) && pending.value.every(field => {
  const raw = String(values.value[field.key] ?? '').trim()
  if (!raw) return field.required === false
  if (field.type === 'text') return raw.length <= 256
  const value = Number(raw)
  return Number.isFinite(value) && value >= 0 && (field.key !== 'pack' || value > 0)
    && (!['safetyDays', 'leadDays', 'inspected', 'defective'].includes(field.key) || Number.isInteger(value))
}))
function save() {
  if (!canSave.value) return
  emit('save', {
    values: Object.fromEntries(pending.value.filter(f => String(values.value[f.key] ?? '').trim()).map(field => [field.key,
      ['safetyDays', 'leadDays', 'inspected', 'defective'].includes(field.key) ? Number(values.value[field.key]) : String(values.value[field.key]).trim(),
    ])),
    reason: reason.value.trim(),
  })
}
</script>

<template>
  <article v-if="pending.length || audit" class="card completion" data-testid="input-completion">
    <h2>{{ pending.length ? '补齐补货数据' : '本次人工补录记录' }}</h2>
    <template v-if="pending.length">
      <p>以下数据缺失或无效，请人工填写。补齐后重新计算，才能生成待审批建议。</p>
      <form @submit.prevent="save">
        <label v-for="field in pending" :key="field.key" :for="'manual-' + field.key">
          <span>{{ field.label }}（{{ field.unit }}）{{ field.required === false ? ' · 可分次补齐' : ' · 必填' }}</span>
          <small>{{ field.impact }}</small>
          <small v-if="field.key==='existingSupply'">只填写已核实归属当前店仓、且能在缺货前到达的数量；确认无有效在途才填写 0。</small>
          <input :id="'manual-' + field.key" v-model="values[field.key]" :type="field.type === 'text' ? 'text' : 'number'" :required="field.required !== false"
            :min="field.key === 'pack' ? '0.000001' : '0'"
            :step="['safetyDays', 'leadDays'].includes(field.key) ? '1' : 'any'"
            :disabled="busy" placeholder="请填写实际值" />
        </label>
        <label for="manual-reason"><span>填写依据或说明</span>
          <textarea id="manual-reason" v-model="reason" required maxlength="500" :disabled="busy"
            placeholder="例如：采购负责人确认的交期、统计销量的时间范围" />
        </label>
        <p>字段不会预填 0 或 1；确认为零的有效业务数据可人工填写 0，箱规须大于 0。</p>
        <button class="primary" type="submit" :disabled="busy || !canSave">保存补录并重新计算</button>
      </form>
    </template>
    <template v-if="audit">
      <div v-for="field in fields.filter(item => item.source === 'MANUAL')" :key="field.key" class="audit-row">
        <span>{{ field.label }}</span><strong>{{ field.value }} {{ field.unit }}</strong>
      </div>
      <p>填写人：{{ readable(audit.actorId) }} · {{ timeText(audit.filledAt) }}</p>
      <p>依据：{{ audit.reason }}</p>
    </template>
  </article>
</template>

<style scoped>
.completion { padding: 16px; border: 1px solid #f1cc76; }
h2 { margin: 0 0 8px; font-size: 16px; }
p { font-size:13px; color: var(--muted); line-height: 1.6; }
form { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
label { display: flex; flex-direction: column; gap: 6px; font-size:13px; }
label:has(textarea), form p, button { grid-column: 1 / -1; }
input, textarea { width: 100%; box-sizing: border-box; padding: 8px; border: 1px solid var(--border); border-radius: 6px; }
textarea { min-height: 64px; resize: vertical; }
.audit-row { display: flex; justify-content: space-between; padding: 6px 0; font-size: 13px; }
</style>
