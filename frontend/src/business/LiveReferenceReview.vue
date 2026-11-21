<script setup lang="ts">
/** 从选定的实播或参与段追溯实际引用，供更正前核对。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

export interface LiveReferenceScope {
  projectId: number
  sessionId: number
  participantId?: number
  label: string
}

const kindLabels = {
  METRIC_CAPTURE: '经营读数',
  SESSION_METRIC: '经营区间',
  PERFORMANCE_ATTRIBUTION: '个人归因',
  ATTENDANCE: '月度出勤',
  PERFORMANCE_INPUT: '绩效输入',
  PERFORMANCE_RESULT: '绩效结果',
  PAYROLL: '工资记录',
  VIOLATION: '违规事实',
  VIOLATION_PARTY: '违规责任',
  MONTHLY_METRIC: '品牌月度经营',
} as const
type Kind = keyof typeof kindLabels

interface ReferenceRow {
  id: number
  label: string
  status_code: string
  revision_no: number | null
  period_month: string | null
  relation: 'DIRECT' | 'TRACEABLE'
  source_ids: Record<string, number>
  interval_ids?: number[]
  interval_count?: number
}
interface ReferenceGroup {
  kind: Kind
  total_count: number
  direct_count: number
  traceable_count: number
  items: ReferenceRow[]
}
interface ReviewReport { groups: ReferenceGroup[] }

const props = defineProps<{ scope?: LiveReferenceScope }>()
const emit = defineEmits<{ close: [] }>()
const report = ref<ReviewReport>()
const selectedKind = ref<Kind>()
const loading = ref(false)
const failure = ref('')
let generation = 0

const group = computed(() => report.value?.groups.find(item => item.kind === selectedKind.value))
const options = computed(() => report.value?.groups.map(item => ({
  value: item.kind,
  label: `${kindLabels[item.kind]} · ${item.total_count} 条`,
})) ?? [])
const statusLabels: Record<string, string> = {
  DRAFT: '草稿', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废',
  GROSS_CONFIRMED: '应发已确认', NET_CONFIRMED: '实发已确认', CLOSED: '已封账',
}
const sourceLabels: Record<string, string> = {
  session_id: '场次', live_participant_id: '参与段', baseline_capture_id: '基线读数', end_capture_id: '结束读数',
  session_metric_id: '经营区间', gsv_source_capture_id: '个人 GSV 来源', matched_evidence_id: '出勤依据',
  matched_attribution_id: '个人归因', performance_input_id: '绩效输入', matched_attendance_id: '月度出勤',
  matched_performance_item_id: '绩效结果', violation_id: '违规事实',
}
const columns = [
  { key: 'record', dataIndex: 'label', title: '引用记录', width: 250 },
  { key: 'period', dataIndex: 'period_month', title: '业务月', width: 100 },
  { key: 'relation', dataIndex: 'relation', title: '引用方式', width: 124 },
  { key: 'status', dataIndex: 'status_code', title: '状态', width: 110 },
]

function linkedSources(row: ReferenceRow) {
  return Object.entries(row.source_ids)
    .filter(([key]) => sourceLabels[key])
    .map(([key, id]) => `${sourceLabels[key]} #${id}`)
    .join(' · ')
}

async function load(scope = props.scope) {
  const token = ++generation
  report.value = undefined
  selectedKind.value = undefined
  loading.value = !!scope
  failure.value = ''
  if (!scope) return
  const query = new URLSearchParams({ project_id: String(scope.projectId), session_id: String(scope.sessionId) })
  if (scope.participantId) query.set('participant_id', String(scope.participantId))
  try {
    const result = await request<ReviewReport>(`/api/preview/operating/live-reference-review/?${query}`)
    if (token !== generation) return
    report.value = result
    selectedKind.value = (result.groups.find(item => item.total_count) ?? result.groups[0])?.kind
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally {
    if (token === generation) loading.value = false
  }
}

watch(() => props.scope, scope => { void load(scope) }, { immediate: true })
</script>

<template>
  <a-modal :open="!!scope" title="更正前核对引用" wrap-class-name="business-dialog" :width="790" @cancel="emit('close')">
    <template v-if="scope">
      <p class="reference-scope">
        <strong>{{ scope.label }}</strong>
        <span class="muted">实播 #{{ scope.sessionId }}<template v-if="scope.participantId"> · 参与段 #{{ scope.participantId }}</template></span>
      </p>
      <p class="muted">可追溯引用通过经营或 HR 来源明细关联。按当前记录编号查询。</p>
      <p v-if="loading" role="status">正在核对引用…</p>
      <a-alert v-if="failure" class="business-alert" type="error" show-icon role="alert" :message="failure">
        <template #action><a-button size="small" @click="load()">重试</a-button></template>
      </a-alert>
      <template v-if="report && group">
        <a-form layout="vertical" :colon="false">
          <a-form-item label="引用类型" html-for="live-reference-kind">
            <a-select id="live-reference-kind" v-model:value="selectedKind" :options="options" aria-label="引用类型"
              :get-popup-container="(trigger: HTMLElement) => trigger.parentElement ?? trigger" />
          </a-form-item>
        </a-form>
        <p role="status">直接引用 {{ group.direct_count }} 条 · 可追溯引用 {{ group.traceable_count }} 条</p>
        <a-alert v-if="group.total_count > group.items.length" class="business-alert" type="info" show-icon
          :message="`共 ${group.total_count} 条，当前列出 ${group.items.length} 条。`" />
        <section :aria-label="kindLabels[group.kind] + '引用明细'" class="reference-table">
          <a-table row-key="id" size="small" :columns="columns" :data-source="group.items" :scroll="{ x: 584 }"
            :pagination="group.items.length > 8 ? { pageSize: 8, showSizeChanger: false } : false"
            :locale="{ emptyText: '此范围暂无该类型引用。' }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'record'">
                <strong>{{ record.label }} #{{ record.id }}</strong>
                <div v-if="record.revision_no" class="muted">V{{ record.revision_no }}</div>
                <div v-if="linkedSources(record)" class="muted">{{ linkedSources(record) }}</div>
                <details v-if="record.interval_ids?.length" class="muted">
                  <summary>已采用经营区间 {{ record.interval_count }} 个</summary>
                  <ul class="reference-intervals">
                    <li v-for="interval in record.interval_ids" :key="interval">经营区间 #{{ interval }}</li>
                  </ul>
                  <p v-if="record.interval_count > record.interval_ids.length">当前列出 {{ record.interval_ids.length }} 个。</p>
                </details>
              </template>
              <span v-else-if="column.key === 'period'">{{ record.period_month?.slice(0, 7) ?? '—' }}</span>
              <span v-else-if="column.key === 'relation'">{{ record.relation === 'DIRECT' ? '直接引用' : '可追溯引用' }}</span>
              <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'CONFIRMED' ? 'success' : 'default'">
                {{ statusLabels[record.status_code] ?? record.status_code }}
              </a-tag>
            </template>
          </a-table>
        </section>
      </template>
    </template>
    <template #footer><a-button @click="emit('close')">关闭</a-button></template>
  </a-modal>
</template>

<style scoped>
.reference-scope { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: baseline; overflow-wrap: anywhere; }
.reference-table { min-width: 0; }
.reference-intervals { margin: 4px 0; padding-inline-start: 22px; }
</style>
