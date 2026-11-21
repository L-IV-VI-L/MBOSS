<script setup lang="ts">
/** 按事实类型登记及确认项目财务来源和违规责任。 */
import { formatBeijingDateTime } from '../shared/dateTime'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Modal } from 'ant-design-vue'
import { ApiError, errorMessage, request } from '../platform/api'
import RevenueEstimatesPanel from './RevenueEstimatesPanel.vue'
import SharedExpenseAllocationPanel from './SharedExpenseAllocationPanel.vue'
import CollectionReviewPanel from './CollectionReviewPanel.vue'
import './records.css'

type Section = 'settlements' | 'monthly-inputs' | 'expenses' | 'violations' | 'parties'
type Value = string | number | null | undefined
type Option = { value: string | number; label: string }
type ChoiceList = 'projects' | 'departments' | 'sessions' | 'members' | 'participants' | 'violations'
  | 'feedback_kinds' | 'expense_categories' | 'expense_assignments' | 'violation_levels' | 'violation_actions'
  | 'responsibilities' | 'hr_effects'
interface Field {
  key: string
  label: string
  type: 'text' | 'amount' | 'month' | 'date' | 'datetime-local' | 'integer' | 'area' | 'choice'
  required?: boolean
  choices?: ChoiceList
}
interface RecordRow {
  id: number
  label: string
  category: string
  project_name: string | null
  status_code: string
  revision_no: number
  supersedes_id: number | null
  fields: Record<string, Value>
}
interface Named { id: number; name: string }
interface Evidence { id: number; employee_id: number; label: string }
interface Options {
  today: string
  projects: (Named & { project_code: string })[]
  departments: Named[]
  sessions: { id: number; project_id: number; room_id: number; label: string }[]
  members: (Evidence & { project_id: number; room_id: number | null })[]
  participants: (Evidence & { session_id: number })[]
  violations: { id: number; project_id: number; session_id: number | null; label: string }[]
  feedback_kinds: Option[]
  expense_categories: Option[]
  expense_assignments: Option[]
  violation_levels: Option[]
  violation_actions: Option[]
  responsibilities: Option[]
  hr_effects: Option[]
}

const base = '/api/preview/finance-sources/'
const sections: Record<Section, { label: string; action: string }> = {
  settlements: { label: '结算反馈', action: '登记财务反馈' },
  'monthly-inputs': { label: '月度财务输入', action: '登记月度输入' },
  expenses: { label: '费用来源', action: '登记费用' },
  violations: { label: '违规事实', action: '登记违规事实' },
  parties: { label: '违规责任', action: '登记违规责任' },
}
const columns = [
  { key: 'record', title: '记录', dataIndex: 'label' },
  { key: 'project', title: '项目', dataIndex: 'project_name', width: 170 },
  { key: 'status', title: '状态', dataIndex: 'status_code', width: 122 },
  { key: 'action', title: '操作', width: 158 },
]
const statuses: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废' }
const project: Field = { key: 'project_id', label: '品牌项目', type: 'choice', choices: 'projects', required: true }
const sourceFields: Field[] = [
  { key: 'source_record_key', label: '来源记录编号', type: 'text', required: true },
  { key: 'source_version_key', label: '来源版本', type: 'text', required: true },
  { key: 'source_reference', label: '凭证或来源说明', type: 'text' },
]
const period: Field = { key: 'period_month', label: '归属月', type: 'month', required: true }

const active = ref<Section>('settlements')
const options = ref<Options>()
const rows = ref<RecordRow[]>([])
const loading = ref(true)
const working = ref(false)
const confirming = ref<number>()
const failure = ref('')
const formFailure = ref('')
const notice = ref('')
const editorOpen = ref(false)
const editing = ref<RecordRow>()
const draft = reactive<Record<string, Value>>({})
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
let initialDraft = ''
let requestSequence = 0

const selectedViolation = computed(() => options.value?.violations.find(row => row.id === draft.violation_id))
const selectedSession = computed(() => options.value?.sessions.find(row => row.id === selectedViolation.value?.session_id))
const selectedMember = computed(() => options.value?.members.find(row => row.id === draft.member_id))
const selectedParticipant = computed(() => options.value?.participants.find(row => row.id === draft.live_participant_id))
const previousIds = computed(() => new Set(rows.value.map(row => row.supersedes_id).filter(id => id !== null)))

const formFields = computed<Field[]>(() => {
  let fields: Field[]
  switch (active.value) {
    case 'settlements': {
      const kind = draft.feedback_kind_code
      const amountFields: Field[] = kind === 'SETTLEMENT' ? [
        { key: 'settlement_amount', label: '确认结款（元）', type: 'amount' },
        { key: 'recognized_income_amount', label: '确认收入（元）', type: 'amount' },
      ] : kind === 'INVOICE' ? [{ key: 'invoice_amount', label: '开票金额（元）', type: 'amount' }]
        : [{ key: 'collection_amount', label: kind === 'REFUND' ? '退款金额（元）' : '到账金额（元）', type: 'amount' }]
      fields = [project, { key: 'feedback_kind_code', label: '反馈类别', type: 'choice', choices: 'feedback_kinds', required: true },
        { key: 'business_period_month', label: '业务归属月', type: 'month', required: true },
        { key: 'settlement_period_month', label: '结算确认月', type: 'month', required: true },
        { key: 'occurred_at', label: '事实发生时刻（北京时间）', type: 'datetime-local', required: true },
        { key: 'financial_record_key', label: '财务单据号', type: 'text', required: true },
        { key: 'related_financial_record_key', label: '关联财务单据号', type: 'text' },
        ...amountFields, { key: 'tax_amount', label: '来源税额（元）', type: 'amount' }]
      break
    }
    case 'monthly-inputs':
      fields = [project, period,
        { key: 'source_line_key', label: '原财务单据行号（仅逐行核对时填写）', type: 'text' },
        { key: 'expected_collection_on', label: '预计回款日', type: 'date' },
        { key: 'project_penalty', label: '项目扣罚（元）', type: 'amount' },
        { key: 'base_cost', label: '基础成本（元）', type: 'amount' },
        { key: 'expense_rate', label: '支出比例（0.05 表示 5%）', type: 'amount' },
        { key: 'sales_expense', label: '销售费用（元）', type: 'amount' },
        { key: 'input_note', label: '输入说明', type: 'area' }]
      break
    case 'expenses':
      fields = [period,
        { key: 'expense_category_code', label: '费用类别', type: 'choice', choices: 'expense_categories', required: true },
        { key: 'assignment_code', label: '费用归属', type: 'choice', choices: 'expense_assignments', required: true },
        { key: 'amount', label: '来源金额（元）', type: 'amount', required: true },
        { key: 'department_id', label: '费用部门', type: 'choice', choices: 'departments' }]
      if (draft.assignment_code === 'DIRECT') fields.push(project)
      if (draft.assignment_code === 'SHARED') fields.push(
        { key: 'allocation_basis', label: '分摊依据', type: 'area' },
        { key: 'allocation_rule_version', label: '分摊规则版本', type: 'text' },
      )
      break
    case 'violations':
      fields = [project,
        { key: 'session_id', label: '关联实播', type: 'choice', choices: 'sessions' },
        { key: 'occurred_at', label: '发生时刻（北京时间）', type: 'datetime-local', required: true },
        { key: 'level_code', label: '已核对等级', type: 'choice', choices: 'violation_levels', required: true },
        { key: 'assessment_point', label: '考核点', type: 'text' },
        { key: 'action_code', label: '实际处理', type: 'choice', choices: 'violation_actions' },
        { key: 'stop_duration_minutes', label: '停播分钟数', type: 'integer' },
        { key: 'restriction_ends_at', label: '限制结束时刻（北京时间）', type: 'datetime-local' },
        { key: 'description', label: '违规事实', type: 'area' },
        { key: 'treatment_note', label: '处理说明', type: 'area' }]
      break
    case 'parties':
      fields = [{ key: 'violation_id', label: '已确认违规', type: 'choice', choices: 'violations', required: true },
        { key: 'member_id', label: '项目成员依据', type: 'choice', choices: 'members' },
        { key: 'live_participant_id', label: '实际参与依据', type: 'choice', choices: 'participants' },
        { key: 'responsibility_code', label: '责任结论', type: 'choice', choices: 'responsibilities', required: true },
        { key: 'hr_effect_code', label: 'HR 处理建议', type: 'choice', choices: 'hr_effects', required: true },
        { key: 'responsibility_note', label: '责任依据', type: 'area' }]
      if (['PERFORMANCE_REVIEW', 'WAGE_REVIEW'].includes(String(draft.hr_effect_code))) {
        fields.push({ key: 'proposed_deduction_amount', label: '建议复核金额（元）', type: 'amount' })
      }
      if (draft.hr_effect_code === 'PERFORMANCE_REVIEW') {
        fields.push({ key: 'performance_cancel_scope', label: '建议复核的业绩区间', type: 'area' })
      }
      break
  }
  if (active.value !== 'parties') fields.push(...sourceFields)
  if (editing.value) fields.push({ key: 'correction_reason', label: '更正原因', type: 'area', required: true })
  return fields
})

function choices(name: ChoiceList): Option[] {
  const data = options.value
  if (!data) return []
  switch (name) {
    case 'projects': return data.projects.map(row => ({ value: row.id, label: `${row.name} · ${row.project_code}` }))
    case 'departments': return data.departments.map(row => ({ value: row.id, label: row.name }))
    case 'sessions': return data.sessions.filter(row => row.project_id === draft.project_id).map(row => ({ value: row.id, label: row.label }))
    case 'violations': return data.violations.map(row => ({ value: row.id, label: row.label }))
    case 'members': return data.members.filter(row => row.project_id === selectedViolation.value?.project_id
      && (!selectedSession.value || row.room_id === selectedSession.value.room_id || row.room_id === null))
      .map(row => ({ value: row.id, label: row.label }))
    case 'participants': return data.participants.filter(row => row.session_id === selectedViolation.value?.session_id)
      .map(row => ({ value: row.id, label: row.label }))
    default: return data[name]
  }
}

function choose(key: string, value: Value) {
  draft[key] = value
  if (key === 'project_id') draft.session_id = undefined
  if (key === 'violation_id') {
    draft.member_id = undefined
    draft.live_participant_id = undefined
  }
  if (key === 'member_id' && value) draft.live_participant_id = undefined
  if (key === 'live_participant_id' && value) draft.member_id = undefined
}

function canEdit(field: Field) {
  if (!editing.value) return true
  if (['source_record_key', 'source_line_key', 'violation_id', 'feedback_kind_code', 'financial_record_key'].includes(field.key)) return false
  if (field.key === 'project_id') return active.value === 'expenses'
  return !(active.value === 'monthly-inputs' && field.key === 'period_month')
}

function openEditor(row?: RecordRow) {
  for (const key of Object.keys(draft)) delete draft[key]
  editing.value = row
  const uuid = crypto.randomUUID()
  const today = options.value?.today ?? ''
  Object.assign(draft, {
    project_id: options.value?.projects[0]?.id,
    source_record_key: uuid, source_version_key: '1', feedback_key: uuid, expense_key: uuid,
    period_month: today.slice(0, 7), business_period_month: today.slice(0, 7), settlement_period_month: today.slice(0, 7),
    feedback_kind_code: 'SETTLEMENT', assignment_code: 'UNASSIGNED', hr_effect_code: 'UNRESOLVED',
  }, row?.fields)
  if (row) {
    for (const key of ['period_month', 'business_period_month', 'settlement_period_month']) {
      if (typeof draft[key] === 'string') draft[key] = draft[key].slice(0, 7)
    }
    draft.source_version_key = `v${row.revision_no + 1}-${uuid.slice(0, 8)}`
  }
  formFailure.value = ''
  initialDraft = JSON.stringify(draft)
  editorOpen.value = true
}

function closeEditor() {
  if (working.value) return
  if (initialDraft === JSON.stringify(draft)) editorOpen.value = false
  else Modal.confirm({ title: '放弃未保存的登记？', okText: '放弃', cancelText: '继续填写', onOk: () => { editorOpen.value = false } })
}

async function loadRows() {
  const sequence = ++requestSequence
  loading.value = true
  failure.value = ''
  try {
    const data = await request<{ items: RecordRow[] }>(`${base}${active.value}/`)
    if (sequence === requestSequence) rows.value = data.items
  } catch (error) {
    if (sequence === requestSequence) failure.value = errorMessage(error)
  } finally {
    if (sequence === requestSequence) loading.value = false
  }
}

async function refresh() {
  try {
    options.value = await request<Options>(`${base}options/`)
    await loadRows()
  } catch (error) {
    failure.value = errorMessage(error)
    loading.value = false
  }
}

function body() {
  const payload: Record<string, string | number> = {}
  for (const field of formFields.value) {
    const raw = draft[field.key]
    const value = typeof raw === 'string' ? raw.trim() : raw
    if (value === '' || value == null) {
      if (field.required) throw new Error(`请填写${field.label}。`)
      continue
    }
    if (field.type === 'integer') {
      const number = Number(value)
      if (!Number.isSafeInteger(number) || number < 0) throw new Error('停播分钟数须为非负整数。')
      payload[field.key] = number
    } else {
      payload[field.key] = field.type === 'month' ? `${value}-01` : value
    }
  }
  if (active.value === 'settlements') payload.feedback_key = String(draft.feedback_key)
  if (active.value === 'expenses') payload.expense_key = String(draft.expense_key)
  if (active.value === 'parties') {
    const employeeId = selectedParticipant.value?.employee_id ?? selectedMember.value?.employee_id
    if (!employeeId) throw new Error('请选择实际参与或项目成员依据。')
    if (editing.value && employeeId !== editing.value.fields.employee_id) throw new Error('更正须保留原责任人员。')
    payload.employee_id = employeeId
  }
  if (editing.value) payload.supersedes_id = editing.value.id
  return payload
}

function sourceSummary(row: RecordRow) {
  const labels: Record<string, string> = {
    settlement_amount: '结款', recognized_income_amount: '确认收入', invoice_amount: '开票',
    collection_amount: row.fields.feedback_kind_code === 'REFUND' ? '退款' : '到账',
    tax_amount: '来源税额', amount: '费用', base_cost: '基础成本', project_penalty: '项目扣罚',
    sales_expense: '销售费用', proposed_deduction_amount: '建议复核',
  }
  const amounts = Object.entries(labels).flatMap(([key, label]) => {
    const value = row.fields[key]
    return value != null ? [`${label} ${value} 元`] : []
  })
  const timing = row.fields.occurred_at ? formatBeijingDateTime(row.fields.occurred_at) : row.fields.period_month
  const businessMonth = row.fields.business_period_month
  const settlementMonth = row.fields.settlement_period_month
  const periods = typeof businessMonth === 'string' && typeof settlementMonth === 'string'
    ? `业务 ${businessMonth.slice(0, 7)} · 结算 ${settlementMonth.slice(0, 7)}` : ''
  return [periods, typeof timing === 'string' ? timing : '', ...amounts].filter(Boolean).join(' · ')
}

async function save() {
  if (working.value) return
  formFailure.value = ''
  working.value = true
  try {
    const record = await request<RecordRow>(`${base}${active.value}/`, 'POST', body())
    editorOpen.value = false
    notice.value = `已登记第 ${record.revision_no} 版。`
    await loadRows()
  } catch (error) {
    formFailure.value = error instanceof Error && !(error instanceof ApiError) ? error.message : errorMessage(error)
  } finally {
    working.value = false
  }
}

async function confirm(row: RecordRow) {
  confirming.value = row.id
  failure.value = ''
  try {
    await request(`${base}${active.value}/${row.id}/confirm/`, 'POST', {})
    notice.value = `已确认第 ${row.revision_no} 版。`
    await refresh()
  } catch (error) {
    failure.value = errorMessage(error)
  } finally {
    confirming.value = undefined
  }
}

const activeTab = ref<Section | 'revenue-estimates' | 'shared-expenses' | 'collection-review'>('settlements')
watch(activeTab, tab => {
  notice.value = ''
  failure.value = ''
  if (tab !== 'revenue-estimates' && tab !== 'shared-expenses' && tab !== 'collection-review') active.value = tab
})
watch(active, () => { rows.value = []; notice.value = ''; void loadRows() })
onMounted(() => { void refresh() })
</script>

<template>
  <div class="page-heading"><h1>财务来源与违规</h1></div>
  <a-alert v-if="failure" type="error" class="business-alert" :message="failure" show-icon />
  <a-alert v-if="notice" type="success" class="business-alert" :message="notice" show-icon role="status" />
  <section class="business-panel business-table" aria-label="财务来源与违规记录">
    <a-tabs v-model:active-key="activeTab">
      <a-tab-pane v-for="(section, key) in sections" :key="key" :tab="section.label">
        <div class="business-actions source-actions">
          <a-button type="primary" :disabled="!options || (key === 'parties' && !options.violations.length)" @click="openEditor()">
            {{ section.action }}
          </a-button>
          <a-button :loading="loading" @click="refresh">刷新</a-button>
          <span v-if="key === 'parties' && options && !options.violations.length" class="muted">请先确认一条违规事实。</span>
        </div>
        <a-table row-key="id" :data-source="rows" :columns="columns" :loading="loading" size="middle"
                 :scroll="{ x: 700 }" :pagination="{ pageSize: 12 }" :locale="{ emptyText: '暂无记录' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'record'">
              <div class="source-record">{{ record.label }}</div>
              <span class="muted">{{ record.category }} · 第 {{ record.revision_no }} 版</span>
              <div v-if="sourceSummary(record)" class="muted source-record">{{ sourceSummary(record) }}</div>
            </template>
            <template v-else-if="column.key === 'project'">{{ record.project_name || '—' }}</template>
            <template v-else-if="column.key === 'status'">
              <a-tag :color="record.status_code === 'CONFIRMED' ? 'green' : undefined">
                {{ statuses[record.status_code] || record.status_code }}
              </a-tag>
              <span v-if="previousIds.has(record.id)" class="muted">已有修订</span>
            </template>
            <template v-else-if="column.key === 'action' && !previousIds.has(record.id) && record.status_code !== 'VOID'">
              <a-popconfirm v-if="record.status_code === 'DRAFT'" title="确认此版本的来源记录？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
                <a-button type="link" size="small" :loading="confirming === record.id">确认</a-button>
              </a-popconfirm>
              <a-button type="link" size="small" :disabled="!!confirming" @click="openEditor(record)">更正</a-button>
            </template>
          </template>
        </a-table>
      </a-tab-pane>
      <a-tab-pane key="revenue-estimates" tab="收入预估">
        <RevenueEstimatesPanel :projects="options?.projects ?? []" :default-month="options?.today.slice(0, 7) ?? ''" />
      </a-tab-pane>
      <a-tab-pane key="collection-review" tab="回款反馈核对">
        <CollectionReviewPanel :projects="options?.projects ?? []" :default-month="options?.today.slice(0, 7) ?? ''" />
      </a-tab-pane>
      <a-tab-pane key="shared-expenses" tab="共享费用分摊">
        <SharedExpenseAllocationPanel :default-month="options?.today.slice(0, 7) ?? ''" />
      </a-tab-pane>
    </a-tabs>
  </section>

  <a-modal wrap-class-name="business-dialog" :open="editorOpen" :title="editing ? '登记更正版本' : sections[active].action" ok-text="保存登记" cancel-text="取消"
           :confirm-loading="working" :mask-closable="false" @ok="save" @cancel="closeEditor">
    <a-alert v-if="formFailure" type="error" :message="formFailure" show-icon class="business-alert" />
    <a-form layout="vertical" :colon="false" :disabled="working" @finish="save">
      <div class="business-grid source-fields">
        <a-form-item v-for="field in formFields" :key="field.key" :label="field.label" :html-for="`finance-${field.key}`" :required="field.required"
                     :class="{ 'source-wide': field.type === 'area' }">
          <a-select v-if="field.type === 'choice' && field.choices" :id="`finance-${field.key}`" :value="draft[field.key] ?? undefined"
                    :options="choices(field.choices)" :aria-label="field.label" :disabled="!canEdit(field)" show-search option-filter-prop="label"
                    :allow-clear="!field.required" :get-popup-container="popupContainer"
                    @update:value="(value: Value) => choose(field.key, value)" />
          <a-textarea v-else-if="field.type === 'area'" :id="`finance-${field.key}`" v-model:value="draft[field.key]" :rows="2" :maxlength="4000" />
          <a-input v-else :id="`finance-${field.key}`" v-model:value="draft[field.key]" :disabled="!canEdit(field)"
                   :type="['month', 'date', 'datetime-local'].includes(field.type) ? field.type : 'text'"
                   :step="field.type === 'datetime-local' ? 1 : undefined"
                   :inputmode="field.type === 'amount' ? 'decimal' : field.type === 'integer' ? 'numeric' : undefined" />
        </a-form-item>
      </div>
    </a-form>
  </a-modal>
</template>

<style scoped>
.source-actions { margin: 0 0 12px; }
.source-record { overflow-wrap: anywhere; }
.source-wide { grid-column: 1 / -1; }
</style>
