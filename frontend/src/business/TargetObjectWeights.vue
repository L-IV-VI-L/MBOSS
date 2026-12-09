<script lang="ts">
/** 直播间和项目人员共用一套权重明细与尾差预览。 */
export type ObjectWeightScope = 'ROOM' | 'EMPLOYEE'
export interface WeightCandidate {
  object_id: number; room_id?: number; employee_id?: number; label: string
  overlap_from: string; overlap_through: string
}
export interface ObjectWeight {
  object_id: number; weight: string
}
export interface ObjectWeightDraft {
  key: number; object_id?: number; weight: string
}
export interface ObjectWeightBasis {
  scope_code: ObjectWeightScope; weights: ObjectWeight[]; tail_id: number
}
export interface ObjectWeightResult {
  basis: ObjectWeightBasis; items: (WeightCandidate & {
    weight: string; target_gsv: string | null; target_settlement: string | null
    gsv_tail: string | null; settlement_tail: string | null
  })[]
}
export interface ObjectWeightSuggestion extends ObjectWeightResult {
  version: string; scope_code: ObjectWeightScope; digest: string; target_roi: string | null; total_weight: string
}
export const objectWeightLabels: Record<ObjectWeightScope, string> = { ROOM: '直播间', EMPLOYEE: '项目人员' }

export function weightIdentity(candidate: WeightCandidate) {
  return candidate.room_id ?? candidate.employee_id ?? candidate.object_id
}

export function weightCandidateOptions(choices: WeightCandidate[]) {
  const counts = new Map<string, number>()
  for (const choice of choices) counts.set(choice.label, (counts.get(choice.label) ?? 0) + 1)
  return choices.map(choice => ({ value: choice.object_id,
    label: (counts.get(choice.label) ?? 0) > 1 ? `${choice.label} · ${choice.overlap_from} 至 ${choice.overlap_through}` : choice.label }))
}
</script>

<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
import { computed } from 'vue'

const props = defineProps<{
  scope: ObjectWeightScope; choices: WeightCandidate[]; rows: ObjectWeightDraft[]; tailId?: number
  result?: ObjectWeightSuggestion; adopted: boolean; loading: boolean; disabled: boolean; error: string; limit: number
}>()
const emit = defineEmits<{
  updateRow: [row: ObjectWeightDraft]; updateTail: [id: number | undefined]; add: []; remove: [key: number]
  preview: []; adopt: []; close: []
}>()

const label = computed(() => objectWeightLabels[props.scope])
const choicesById = computed(() => new Map(props.choices.map(item => [item.object_id, item])))
const choiceOptions = computed(() => weightCandidateOptions(props.choices))
const optionsById = computed(() => new Map(choiceOptions.value.map(option => [option.value, option])))
const tailChoices = computed(() => props.rows.flatMap(row => {
  const option = row.object_id == null ? undefined : optionsById.value.get(row.object_id)
  return option ? [option] : []
}))
const maxRows = computed(() => Math.min(props.limit, new Set(props.choices.map(weightIdentity)).size))
const columns = computed(() => [
  { key: 'object', dataIndex: 'label', title: label.value, width: 208 },
  { key: 'weight', dataIndex: 'weight', title: '权重', width: 108, align: 'right' as const },
  { key: 'gsv', dataIndex: 'target_gsv', title: 'GSV（元）', width: 160, align: 'right' as const },
  { key: 'settlement', dataIndex: 'target_settlement', title: '结款（元）', width: 160, align: 'right' as const },
])
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function optionsFor(row: ObjectWeightDraft) {
  // 同一物理直播间或同一员工只取一个确认关系作为来源。
  const assigned = new Set(props.rows.flatMap(other => {
    if (other.key === row.key || other.object_id == null) return []
    const choice = choicesById.value.get(other.object_id)
    return choice ? [weightIdentity(choice)] : []
  }))
  return props.choices.map((choice, index) => ({ ...choiceOptions.value[index], disabled: assigned.has(weightIdentity(choice)) }))
}
</script>

<template>
  <section class="breakdown-row" :aria-label="`${label}权重`">
    <div class="business-actions">
      <h2 class="weight-heading">{{ label }}权重</h2>
      <a-button type="link" size="small" @click="emit('close')">返回{{ label }}手工分解</a-button>
    </div>
    <p class="muted">选择本月已确认的{{ label }}关系，权重须大于零，最多四位整数和八位小数。GSV 保留六位小数，结款保留两位小数，尾差归入所选对象。</p>
    <a-alert v-if="!choices.length" type="info" class="business-alert" :message="`本月没有已确认的${label}关系。`" show-icon />
    <div v-for="(row, index) in rows" :key="row.key" class="weight-input-row">
      <a-form-item :label="`权重${label} ${index + 1}`" :html-for="`target-weight-${scope}-${row.key}`" required>
        <a-select :id="`target-weight-${scope}-${row.key}`" :value="row.object_id" :aria-label="`权重${label} ${index + 1}`"
          :options="optionsFor(row)" :get-popup-container="popupContainer" placeholder="选择已确认关系" show-search option-filter-prop="label"
          @update:value="(objectId: number) => emit('updateRow', { ...row, object_id: objectId })" />
        <div v-if="row.object_id && choicesById.has(row.object_id)" class="muted source-period">
          本月有效 {{ choicesById.get(row.object_id)?.overlap_from }} 至 {{ choicesById.get(row.object_id)?.overlap_through }}
        </div>
        <div v-else-if="row.object_id" class="muted source-period">原关系已不可选，请重新选择。</div>
      </a-form-item>
      <a-form-item :label="`${label}权重 ${index + 1}`" :html-for="`target-weight-value-${scope}-${row.key}`" required>
        <a-input :id="`target-weight-value-${scope}-${row.key}`" :value="row.weight" inputmode="decimal"
          @update:value="(weight: string) => emit('updateRow', { ...row, weight })" />
      </a-form-item>
      <a-button v-if="rows.length > 1" type="link" size="small" danger
        :aria-label="`移除权重${label} ${index + 1}`" @click="emit('remove', row.key)">移除</a-button>
    </div>
    <a-button size="small" class="weight-add" :disabled="rows.length >= maxRows" @click="emit('add')">添加权重{{ label }}</a-button>
    <a-form-item :label="`尾差归属${label}`" :html-for="`target-tail-${scope}`" required>
      <a-select :id="`target-tail-${scope}`" :value="tailId" :aria-label="`尾差归属${label}`"
        :options="tailChoices" :get-popup-container="popupContainer" :placeholder="`从已选${label}中选择`"
        @update:value="(id: number) => emit('updateTail', id)" />
    </a-form-item>
    <a-alert v-if="error" type="error" :message="error" class="business-alert" role="alert" show-icon />
    <div class="business-actions">
      <a-button :loading="loading" :disabled="disabled || !choices.length" @click="emit('preview')">预览目标建议</a-button>
      <a-button v-if="result && !adopted" type="primary" @click="emit('adopt')">采用目标建议</a-button>
      <a-tag v-if="adopted" color="success">已采用目标建议</a-tag>
    </div>
    <section v-if="result" class="business-table weight-result" :aria-label="`${label}目标建议`">
      <p class="muted">权重合计 {{ formatDecimal(result.total_weight) }}。采用建议会替换本维度同指标的明细，其他维度保留。</p>
      <a-table row-key="object_id" :columns="columns" :data-source="result.items" :pagination="false" size="small" :scroll="{ x: 636 }">
        <template #bodyCell="{ column, record, text }">
          <template v-if="column.key === 'object'">
            <strong>{{ record.label }}</strong>
            <div v-if="record.object_id === result.basis.tail_id" class="muted">尾差归属</div>
          </template>
          <template v-else>
            <span>{{ formatDecimal(text, { empty: '未登记' }) }}</span>
            <div v-if="column.key === 'gsv' && record.gsv_tail && record.gsv_tail !== '0.000000'" class="muted">含尾差 {{ formatDecimal(record.gsv_tail) === '0.00' ? '不足 0.01' : formatDecimal(record.gsv_tail) }} 元</div>
            <div v-if="column.key === 'settlement' && record.settlement_tail && record.settlement_tail !== '0.00'" class="muted">含尾差 {{ formatDecimal(record.settlement_tail) }} 元</div>
          </template>
        </template>
      </a-table>
      <p v-if="result.target_roi != null" class="muted">品牌月度 ROI {{ formatDecimal(result.target_roi) }} 倍</p>
    </section>
  </section>
</template>
