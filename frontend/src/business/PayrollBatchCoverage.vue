<script setup lang="ts">
/** 按选定工资批次版本查找还需处理的任用，复用现有计薪来源详情。 */
import { ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

const props = defineProps<{ batchId: number; batchLabel: string }>()
const emit = defineEmits<{ review: [id: number, label: string]; payroll: [id: number] }>()

const labels = {
  NOT_TRIED: '尚未试算', DRAFT_INCOMPLETE: '草稿待补', GROSS_PENDING: '待确认应发',
  TAX_PENDING: '待财务税额', NET_PENDING: '待确认实发', NET_CONFIRMED: '实发已确认', VOID: '已作废', UNMATCHED: '任用待匹配',
}
type State = keyof typeof labels
type Issue = { code: string; message: string }
type Row = {
  employment_id: number | null; employee_name: string; employee_no: string | null; payroll_id: number | null
  state_code: State; next_stage: { status_code: 'BLOCKED' | 'ACTION_REQUIRED' | 'READY'; issues: Issue[] } | null
}
interface Coverage {
  batch_id: number; batch_kind_code: string; status_code: string; current: boolean
  business_period_start: string; business_period_end: string
  candidate_count: number; filtered_count: number; counts: Record<State, number>; page: number; page_size: number; items: Row[]
}

const open = ref(false)
const query = ref('')
const state = ref<State | ''>('')
const loading = ref(false)
const failure = ref('')
const result = ref<Coverage>()
let afterClose: (() => void) | undefined
let generation = 0
const choices = [{ value: '', label: '全部候选任用' }, ...Object.entries(labels).map(([value, label]) => ({ value, label }))]
const columns = [
  { title: '员工及任用', key: 'employment', width: 180 },
  { title: '处理进度', key: 'state', width: 120 },
  { title: '下一步待补来源', key: 'issue', width: 310 },
  { title: '操作', key: 'action', width: 106 },
]
const rowKey = (row: Row) => row.employment_id ? `employment-${row.employment_id}` : `payroll-${row.payroll_id}`
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

async function load(page = 1) {
  const batchId = props.batchId
  const token = ++generation
  loading.value = true
  failure.value = ''
  const params = new URLSearchParams({ q: query.value.trim(), state: state.value, page: String(page) })
  try {
    const response = await request<Coverage>(`/api/preview/payroll/batches/${batchId}/readiness-coverage/?${params}`)
    if (token === generation && open.value && response.batch_id === batchId) result.value = response
  } catch (error) {
    if (token === generation) { result.value = undefined; failure.value = errorMessage(error) }
  } finally { if (token === generation) loading.value = false }
}

watch([open, () => props.batchId], ([visible]) => {
  generation += 1
  loading.value = false
  result.value = undefined
  failure.value = ''
  query.value = ''
  state.value = ''
  if (visible) void load()
})

function review(row: Row) {
  const { employment_id: employmentId, payroll_id: payrollId } = row
  if (employmentId !== null) afterClose = () => emit('review', employmentId, `${row.employee_name} · ${row.employee_no}`)
  else if (payrollId !== null) afterClose = () => emit('payroll', payrollId)
  open.value = false
}

function finishClose() {
  const action = afterClose
  afterClose = undefined
  action?.()
}
</script>

<template>
  <a-button @click="open = true">核对批次任用</a-button>
  <a-modal :open="open" title="批次任用覆盖" :width="840" wrap-class-name="business-dialog"
    :mask-closable="false" :after-close="finishClose" @cancel="open = false">
    <p><strong>{{ batchLabel }}</strong>
      <a-tag v-if="result && !result.current" class="coverage-history">历史批次版本</a-tag>
      <a-tag v-if="result?.status_code === 'VOID'" class="coverage-history">已作废</a-tag>
    </p>
    <p class="muted">候选任用仅用于核对来源，实际发薪以已确认的工资为准。</p>
    <a-form class="business-row coverage-filters" layout="vertical" :colon="false" @submit="load()">
      <a-form-item label="姓名或工号" html-for="coverage-search">
        <a-input id="coverage-search" v-model:value="query" :maxlength="128" allow-clear />
      </a-form-item>
      <a-form-item label="处理进度" html-for="coverage-state">
        <a-select id="coverage-state" v-model:value="state" aria-label="处理进度" :options="choices" :get-popup-container="popup" />
      </a-form-item>
      <a-button class="query-action" type="primary" html-type="submit" :loading="loading">查询任用</a-button>
    </a-form>
    <a-alert v-if="failure" type="error" class="business-alert" show-icon :message="failure" />
    <section v-if="result" aria-label="批次任用覆盖结果">
      <p class="coverage-summary" role="status">
        候选任用 {{ result.candidate_count }} 条 · 任用待匹配 {{ result.counts.UNMATCHED }} 条
        <span class="muted"> · {{ result.business_period_start }} 至 {{ result.business_period_end }} 前</span>
      </p>
      <div class="business-actions coverage-counts" aria-label="各进度记录数">
        <button v-for="(label, code) in labels" v-show="result.counts[code] > 0" :key="code" class="coverage-count"
          type="button" :aria-pressed="state === code" :disabled="loading" @click="state = code; load()">
          {{ label }} {{ result.counts[code] }}
        </button>
      </div>
      <p v-if="result.batch_kind_code === 'SUPPLEMENT'" class="muted">补差范围为本版已有工资或本月已有确认差额的任用。</p>
      <div class="coverage-table">
        <a-table :row-key="rowKey" :columns="columns" :data-source="result.items" :loading="loading"
          :scroll="{ x: 716 }" :pagination="false" :locale="{ emptyText: '没有符合条件的记录' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'employment'"><strong>{{ record.employee_name }}</strong>
              <br><span class="muted">{{ record.employee_no ?? '尚未匹配任用' }}</span></template>
            <template v-else-if="column.key === 'state'"><a-tag>{{ labels[record.state_code as State] }}</a-tag></template>
            <template v-else-if="column.key === 'issue'">
              <ul v-if="record.next_stage?.issues.length" class="coverage-issues">
                <li v-for="issue in record.next_stage.issues" :key="issue.code">{{ issue.message }}</li>
              </ul>
              <span v-else-if="record.next_stage?.status_code === 'READY'">当前阶段来源已齐</span>
              <span v-else-if="record.state_code === 'UNMATCHED'">工资草稿 #{{ record.payroll_id }} 待选择计薪任用。</span>
              <span v-else class="muted">—</span>
            </template>
            <a-button v-else-if="column.key === 'action' && record.employment_id !== null" type="link" size="small"
              :disabled="loading" @click="review(record)">核对来源</a-button>
            <a-button v-else-if="column.key === 'action' && record.payroll_id !== null" type="link" size="small"
              :disabled="loading" @click="review(record)">查看草稿</a-button>
          </template>
        </a-table>
      </div>
      <div v-if="result.filtered_count > result.page_size" class="business-actions coverage-paging" aria-label="任用结果分页">
        <a-button :disabled="loading || result.page === 1" @click="load(result.page - 1)">上一页</a-button>
        <span>第 {{ result.page }} 页 · 共 {{ result.filtered_count }} 条</span>
        <a-button :disabled="loading || result.page * result.page_size >= result.filtered_count" @click="load(result.page + 1)">下一页</a-button>
      </div>
    </section>
    <p v-else-if="loading" class="muted" role="status">正在核对批次任用…</p>
    <template #footer><a-button @click="open = false">关闭</a-button></template>
  </a-modal>
</template>

<style scoped>
.coverage-history { margin-inline-start: 8px; }
.coverage-filters { margin-block: 16px; }
.coverage-summary { margin: 0 0 8px; }
.coverage-counts { margin-block-end: 12px; }
.coverage-count {
  min-height: 32px; padding-inline: 8px; border: 1px solid var(--line); border-radius: var(--radius);
  background: var(--surface); color: var(--ink); cursor: pointer;
}
.coverage-count[aria-pressed='true'] { border-color: var(--primary); color: var(--primary); }
.coverage-count:disabled { color: var(--muted); cursor: wait; }
@media (max-width: 760px) { .coverage-count { min-height: 44px; } }
.coverage-table { min-width: 0; }
.coverage-issues { margin: 0; padding-inline-start: 16px; overflow-wrap: anywhere; }
.coverage-paging { margin-block-start: 12px; }
</style>
