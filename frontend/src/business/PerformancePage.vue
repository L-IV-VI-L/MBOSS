<script setup lang="ts">
/** 登记实际采用的绩效事实，确认后可逐条核对来源。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Modal } from 'ant-design-vue'
import { ApiError, errorMessage, request } from '../platform/api'
import './records.css'

interface Choice { id: number; label: string }
interface Binding extends Choice {
  scope: 'ROOM' | 'PROJECT' | 'MANAGED_PROJECTS'
  plan_version_id: number
  inputs: { code: string; unit_code: string }[]
}
interface ManagedProject extends Choice {
  covered_from: string; covered_to: string; monthly_metrics: Choice[]; targets: Choice[]
  monthly_metric_requires_no_live_review?: boolean
  monthly_metric_requires_live_fact_review?: boolean
}
interface InputOptions {
  employees: Choice[]; employments: Choice[]; bindings: Binding[]; members: Choice[]; attributions: Choice[]
  monthly_metrics: Choice[]; targets: Choice[]; managed_projects: ManagedProject[]
  monthly_metric_requires_no_live_review?: boolean
  monthly_metric_requires_live_fact_review?: boolean
  settlement_feedbacks?: Choice[]
}
interface Source {
  id: number; kind: string; metric_code: string | null; unit_code: string | null; adopted_value: string | null
  source_id: number | null; source_revision: number | null; project_name: string | null
  covered_from: string | null; covered_to: string | null
  financial_record_key?: string | null; business_period_month?: string | null; settlement_period_month?: string | null
}
interface InputRecord {
  id: number; input_key: string; employee_id: number; employee_name: string; employment_id: number | null
  employee_no: string | null; member_id: number | null; member_plan_id: number | null; plan_version_id: number | null
  binding_label: string | null; stale_member_plan: boolean; business_period_start: string; business_period_end: string
  source_record_key: string; source_version_key: string; source_reference: string | null
  monthly_metric_id: number | null; monthly_metric_revision: number | null; target_id: number | null; target_revision: number | null
  requested_monthly_metric_id: number | null; requested_target_id: number | null
  attribution_ids: number[]; stale_attribution_ids: number[]; managed_projects: [number, string, string, number | null, number | null][]
  stale_monthly_metric_ids: number[]; stale_target_ids: number[]
  live_fact_invalidated_monthly_metric_ids?: number[]
  settlement_feedback_id?: number | null; requested_settlement_feedback_id?: number | null
  settlement_coverage_note?: string | null; stale_settlement_feedback_ids?: number[]
  personal_gmv: string | null; personal_gsv: string | null; ad_spend_amount: string | null; target_amount: string | null
  extra_values: Record<string, { value: string; unit_code: string }> | null; sources: Source[]
  incomplete_reason: string | null; status_code: string; revision_no: number; is_latest: boolean
}
interface ManagedSelection { monthlyMetricId?: number; targetId?: number }

const MONTHLY_INPUTS = '/api/preview/performance-inputs/'
const monthlyRollupReviewMessage = '此方案需要汇总的 GMV 或投放消耗。请先在月度经营复核并确认新版。'
const statuses: Record<string, string> = { CONFIRMED: '已确认', INCOMPLETE: '待补齐', DRAFT: '待确认', VOID: '已作废' }
const metricLabels: Record<string, string> = {
  personal_gmv: '个人 GMV', personal_gsv: '个人 GSV', personal_ad_spend: '个人投放消耗',
  session_interval_roi: '已确认实播区间 ROI',
  project_gmv: '品牌 GMV', project_gsv: '品牌 GSV', project_ad_spend: '品牌投放消耗',
  project_settlement: '品牌结款实际', settlement_coverage_note: '结款覆盖说明',
  target_gsv: 'GSV 目标', target_settlement: '结款目标', target_roi: 'ROI 目标',
}
const sourceLabels: Record<string, string> = { ATTRIBUTION: '个人归因', MANAGED_SCOPE: '管理范围', PROJECT_METRIC: '品牌经营',
  PROJECT_TARGET: '品牌目标', PROJECT_SETTLEMENT: '确认结款来源' }
const columns = [
  { title: '员工及任用工号', key: 'person', width: 164 }, { title: '适用方案', key: 'binding', width: 240 },
  { title: '业绩期间', key: 'period', width: 215 }, { title: '状态', key: 'status', width: 180 },
  { title: '操作', key: 'actions', width: 238 },
]

const month = ref('')
const appliedMonth = ref('')
const records = ref<InputRecord[]>([])
const options = ref<InputOptions>()
const listLoading = ref(false)
const optionsLoading = ref(false)
const saving = ref(false)
const confirming = ref<number>()
const pageError = ref('')
const formError = ref('')
const optionsError = ref('')
const notice = ref('')
const editor = ref(false)
const previous = ref<InputRecord>()
const details = ref<InputRecord>()
const refreshedSources = ref(false)
const correctionWarning = computed(() => {
  if (refreshedSources.value) return '项目来源选项已更新，已清除失效选择，请重新选择。'
  const record = previous.value
  if (!record) return ''
  if (record.stale_member_plan) return '原适用方案绑定已有确认更正，请选择当前方案并重新核对来源。'
  if (record.stale_settlement_feedback_ids?.length) return '原结款来源已有确认更正，请选择当前确认结款来源，并重新填写覆盖说明。'
  if (record.live_fact_invalidated_monthly_metric_ids?.length) return '月报采用的实播已有确认更正，请重新核对月度 GMV 和投放消耗。'
  const monthly = record.stale_monthly_metric_ids.length || record.stale_target_ids.length
  if (monthly && record.stale_attribution_ids.length) return '原项目来源已有确认更正，请选择当前归因、经营或目标版本。'
  if (monthly) return '原项目月度来源已有确认更正，请选择当前经营或目标版本。'
  return record.stale_attribution_ids.length ? '原项目来源已有确认更正，请选择当前归因版本。' : ''
})
const draft = reactive({
  start: '', end: '', employeeId: undefined as number | undefined, employmentId: undefined as number | undefined,
  bindingId: undefined as number | undefined, memberId: undefined as number | undefined,
  monthlyMetricId: undefined as number | undefined, targetId: undefined as number | undefined,
  settlementFeedbackId: undefined as number | undefined, settlementCoverageNote: '',
  attributionIds: [] as number[], managedIds: [] as number[], managed: {} as Record<number, ManagedSelection>,
  reference: '', reason: '',
})
let listRequest = 0
let optionsRequest = 0
let writeKey = ''
let initialDraft = ''

const listCurrent = computed(() => !!appliedMonth.value && appliedMonth.value === month.value)
const binding = computed(() => options.value?.bindings.find(item => item.id === draft.bindingId))
const requestedCodes = computed(() => new Set(binding.value?.inputs.map(item => item.code)))
const needsAttribution = computed(() => ['personal_gmv', 'personal_gsv', 'personal_ad_spend', 'session_interval_roi'].some(code => requestedCodes.value.has(code)))
const needsMonthlyMetric = computed(() => ['project_gmv', 'project_gsv', 'project_ad_spend'].some(code => requestedCodes.value.has(code)))
const needsSettlement = computed(() => requestedCodes.value.has('project_settlement'))
const needsTarget = computed(() => ['target_gsv', 'target_settlement', 'target_roi'].some(code => requestedCodes.value.has(code)))
const fullSettlementMonth = computed(() => draft.start === `${appliedMonth.value}-01` && draft.end === nextMonthStart(appliedMonth.value))
const settlementOptions = computed(() => options.value?.settlement_feedbacks ?? [])
const chosenProjects = computed(() => (options.value?.managed_projects ?? []).filter(item => draft.managedIds.includes(item.id)))
const choices = (items: Choice[] = []) => items.map(item => ({ value: item.id, label: item.label }))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const metricLabel = (code: string) => metricLabels[code] ?? code
const missingLabel = (reason: string) => reason.split('、').map(metricLabel).join('、')
const dateLabel = (start: string, end: string) => `${start} 至 ${end}`

function nextMonthStart(value: string) {
  const [year = 0, monthNo = 0] = value.split('-').map(Number)
  const yearNo = monthNo === 12 ? year + 1 : year
  const nextMonth = monthNo === 12 ? 1 : monthNo + 1
  return `${String(yearNo).padStart(4, '0')}-${String(nextMonth).padStart(2, '0')}-01`
}

async function reload() {
  if (!month.value) return
  const selected = month.value
  const id = ++listRequest
  pageError.value = ''
  listLoading.value = true
  try {
    const params = new URLSearchParams({ period_month: `${selected}-01` })
    const result = await request<{ items: InputRecord[] }>(`${MONTHLY_INPUTS}?${params}`)
    if (id === listRequest) { records.value = result.items; appliedMonth.value = selected }
  } catch (error) {
    if (id === listRequest) pageError.value = errorMessage(error)
  } finally { if (id === listRequest) listLoading.value = false }
}

async function loadOptions() {
  const id = ++optionsRequest
  const { start, end, employeeId, bindingId, memberId } = draft
  const key = writeKey
  if (!editor.value || !start || !end || end <= start) {
    optionsLoading.value = false
    return false
  }
  const isCurrent = () => id === optionsRequest && editor.value && key === writeKey &&
    start === draft.start && end === draft.end && employeeId === draft.employeeId &&
    bindingId === draft.bindingId && memberId === draft.memberId
  const params = new URLSearchParams({ business_period_start: start, business_period_end: end })
  if (employeeId) params.set('employee_id', String(employeeId))
  if (bindingId) params.set('member_plan_id', String(bindingId))
  if (memberId) params.set('member_id', String(memberId))
  optionsError.value = ''
  optionsLoading.value = true
  try {
    const result = await request<InputOptions>(`/api/preview/performance-input-options/?${params}`)
    if (isCurrent()) {
      options.value = result
      return reconcileCorrectionSources(result)
    }
  } catch (error) {
    if (isCurrent()) { options.value = undefined; optionsError.value = errorMessage(error) }
  } finally { if (id === optionsRequest) optionsLoading.value = false }
  return false
}

watch(() => [editor.value, draft.start, draft.end, draft.employeeId, draft.bindingId, draft.memberId], loadOptions)
onMounted(async () => {
  try {
    const result = await request<{ target_month: string }>('/api/preview/options/')
    month.value = result.target_month.slice(0, 7)
    await reload()
  } catch (error) { pageError.value = errorMessage(error) }
})

function resetBindingSources() {
  Object.assign(draft, { memberId: undefined, monthlyMetricId: undefined, targetId: undefined,
    settlementFeedbackId: undefined, settlementCoverageNote: '', attributionIds: [], managedIds: [], managed: {} })
}

function setSettlementFeedback(id?: number) {
  if (id === draft.settlementFeedbackId) return
  draft.settlementFeedbackId = id
  draft.settlementCoverageNote = ''
}

function resetEmployeeSources() {
  draft.employmentId = undefined
  draft.bindingId = undefined
  resetBindingSources()
}

function setManagedSource(id: number, field: keyof ManagedSelection, value: unknown) {
  const selection = draft.managed[id] ?? {}
  selection[field] = typeof value === 'number' ? value : undefined
  draft.managed[id] = selection
}

function selectManagedProjects(ids: number[]) {
  draft.managedIds = ids
  if (!optionsLoading.value && options.value) reconcileCorrectionSources(options.value)
}

function sourceNeedsReview(record: InputRecord) {
  return record.stale_member_plan || record.stale_attribution_ids.length > 0 || record.stale_monthly_metric_ids.length > 0
    || record.stale_target_ids.length > 0 || !!record.stale_settlement_feedback_ids?.length
}

function sourceReviewLabel(record: InputRecord) {
  if (record.stale_member_plan) return '原适用方案绑定已有确认更正'
  return record.stale_settlement_feedback_ids?.length ? '原结款来源已有确认更正' : '原项目来源已有确认更正'
}

function currentSource(id?: number | null, stale?: number[]) {
  return id != null && !stale?.includes(id) ? id : undefined
}

function reconcileCorrectionSources(available: InputOptions) {
  if (!binding.value) return false
  const before = JSON.stringify(draft)
  const retain = (id: number | undefined, choices: Choice[]) => choices.some(choice => choice.id === id) ? id : undefined
  if (needsSettlement.value && draft.settlementFeedbackId && !retain(draft.settlementFeedbackId, available.settlement_feedbacks ?? [])) {
    setSettlementFeedback(undefined)
  }
  if (previous.value && binding.value.scope === 'MANAGED_PROJECTS') {
    const projects = new Map(available.managed_projects.map(project => [project.id, project]))
    draft.managedIds = draft.managedIds.filter(id => {
      const project = projects.get(id)
      if (!project) {
        delete draft.managed[id]
        return false
      }
      const selection = draft.managed[id]
      if (selection && needsMonthlyMetric.value) selection.monthlyMetricId = retain(selection.monthlyMetricId, project.monthly_metrics)
      if (selection && needsTarget.value) selection.targetId = retain(selection.targetId, project.targets)
      return true
    })
  } else if (previous.value) {
    if (binding.value.scope === 'ROOM' && draft.memberId && needsAttribution.value) {
      draft.attributionIds = draft.attributionIds.filter(id => available.attributions.some(choice => choice.id === id))
    }
    if (needsMonthlyMetric.value) draft.monthlyMetricId = retain(draft.monthlyMetricId, available.monthly_metrics)
    if (needsTarget.value) draft.targetId = retain(draft.targetId, available.targets)
  }
  const after = JSON.stringify(draft)
  if (before === after) return false
  refreshedSources.value = true
  if (before === initialDraft) initialDraft = after
  return true
}

function open(record?: InputRecord) {
  if (!listCurrent.value) return
  previous.value = record
  options.value = undefined
  refreshedSources.value = false
  const managed = record?.managed_projects ?? []
  const settlementId = record?.stale_member_plan ? undefined : currentSource(record?.settlement_feedback_id ?? record?.requested_settlement_feedback_id,
    record?.stale_settlement_feedback_ids)
  Object.assign(draft, {
    start: record?.business_period_start ?? `${appliedMonth.value}-01`,
    end: record?.business_period_end ?? nextMonthStart(appliedMonth.value),
    employeeId: record?.employee_id, employmentId: record?.employment_id ?? undefined,
    bindingId: record?.stale_member_plan ? undefined : record?.member_plan_id ?? undefined,
    memberId: record?.stale_member_plan ? undefined : record?.member_id ?? undefined,
    monthlyMetricId: currentSource(record?.monthly_metric_id ?? record?.requested_monthly_metric_id, record?.stale_monthly_metric_ids),
    targetId: currentSource(record?.target_id ?? record?.requested_target_id, record?.stale_target_ids),
    settlementFeedbackId: settlementId, settlementCoverageNote: settlementId ? record?.settlement_coverage_note ?? '' : '',
    attributionIds: (record?.attribution_ids ?? []).filter(id => !record?.stale_attribution_ids.includes(id)),
    managedIds: managed.map(item => item[0]),
    managed: Object.fromEntries(managed.map(([id, , , monthlyMetricId, targetId]) =>
      [id, { monthlyMetricId: currentSource(monthlyMetricId, record?.stale_monthly_metric_ids),
        targetId: currentSource(targetId, record?.stale_target_ids) }])),
    reference: record?.source_reference ?? '', reason: '',
  })
  initialDraft = JSON.stringify(draft)
  formError.value = ''
  optionsError.value = ''
  notice.value = ''
  writeKey = crypto.randomUUID()
  editor.value = true
}

function closeEditor() {
  if (saving.value) return
  if (initialDraft === JSON.stringify(draft)) { editor.value = false; return }
  Modal.confirm({ title: '放弃未保存的修改？', okText: '放弃修改', cancelText: '继续编辑', onOk: () => { editor.value = false } })
}

async function save() {
  if (saving.value || optionsLoading.value || !listCurrent.value) return
  formError.value = ''
  if (!draft.employeeId || !draft.start || !draft.end || draft.end <= draft.start) {
    formError.value = '请选择员工，并填写有效的业绩开始日和排他截止日。'
    return
  }
  if (previous.value && !draft.reason.trim()) { formError.value = '请填写更正原因。'; return }
  if ((draft.bindingId || previous.value?.member_plan_id) && !binding.value) { formError.value = '请重新核对所选适用方案。'; return }
  if (chosenProjects.value.length !== draft.managedIds.length) { formError.value = '请重新选择当前有效的管理项目。'; return }
  if (needsSettlement.value && (binding.value?.scope !== 'PROJECT' || !fullSettlementMonth.value)) {
    formError.value = '品牌结款方案须采用单一品牌及完整业务月。请核对适用方案和业绩期间。'
    return
  }
  if (needsSettlement.value && draft.settlementFeedbackId
    && (!settlementOptions.value.some(item => item.id === draft.settlementFeedbackId) || !draft.settlementCoverageNote.trim())) {
    formError.value = '请选择当前确认结款来源并填写覆盖整月的说明。'
    return
  }

  saving.value = true
  try {
    const result = await request<InputRecord>(MONTHLY_INPUTS, 'POST', {
      input_key: previous.value?.input_key ?? writeKey, source_record_key: previous.value?.source_record_key ?? writeKey,
      source_version_key: writeKey, employee_id: draft.employeeId, employment_id: draft.employmentId,
      period_month: `${appliedMonth.value}-01`, business_period_start: draft.start, business_period_end: draft.end,
      member_plan_id: draft.bindingId, plan_version_id: binding.value?.plan_version_id, member_id: draft.memberId,
      attribution_ids: needsAttribution.value ? draft.attributionIds : [],
      monthly_metric_id: needsMonthlyMetric.value ? draft.monthlyMetricId : undefined,
      settlement_feedback_id: needsSettlement.value ? draft.settlementFeedbackId : undefined,
      settlement_coverage_note: needsSettlement.value && draft.settlementFeedbackId ? draft.settlementCoverageNote.trim() : undefined,
      target_id: needsTarget.value ? draft.targetId : undefined,
      managed_projects: chosenProjects.value.map(project => ({
        member_id: project.id, covered_from: project.covered_from, covered_to: project.covered_to,
        monthly_metric_id: needsMonthlyMetric.value ? draft.managed[project.id]?.monthlyMetricId : undefined,
        target_id: needsTarget.value ? draft.managed[project.id]?.targetId : undefined,
      })),
      source_reference: draft.reference.trim() || undefined, supersedes_id: previous.value?.id,
      correction_reason: draft.reason.trim() || undefined,
    })
    editor.value = false
    notice.value = result.status_code === 'INCOMPLETE' ? '已保存为待补齐。' : '绩效输入已保存，等待确认。'
    await reload()
  } catch (error) {
    formError.value = errorMessage(error)
    if (previous.value && error instanceof ApiError && error.status === 400 && await loadOptions()) formError.value = ''
  }
  finally { saving.value = false }
}

async function confirm(record: InputRecord) {
  if (confirming.value || !listCurrent.value) return
  confirming.value = record.id
  pageError.value = ''
  notice.value = ''
  try {
    await request(`${MONTHLY_INPUTS}${record.id}/confirm/`, 'POST', {})
    notice.value = '绩效输入已确认。采用的任用、方案和来源版本已固定。'
    await reload()
  } catch (error) { pageError.value = errorMessage(error) }
  finally { confirming.value = undefined }
}

const detailValues = computed(() => {
  const record = details.value
  if (!record) return []
  const values = [
    { label: '个人 GMV', value: record.personal_gmv }, { label: '个人 GSV', value: record.personal_gsv },
    { label: '采用的投放消耗', value: record.ad_spend_amount }, { label: '采用的目标', value: record.target_amount },
  ].filter(item => item.value !== null)
  for (const [code, item] of Object.entries(record.extra_values ?? {})) {
    values.push({ label: metricLabel(code), value: `${item.value} ${item.unit_code}` })
  }
  return values
})
</script>

<template>
  <div class="page-heading"><h1>绩效输入</h1></div>
  <a-alert v-if="pageError" class="business-alert" type="error" show-icon role="alert" :message="pageError" />
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-form class="business-panel business-row" layout="vertical" @submit="reload">
    <a-form-item label="核算月份" html-for="performance-month">
      <a-input id="performance-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :loading="listLoading">查询绩效输入</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="绩效输入版本">
    <div class="business-actions performance-actions">
      <a-button type="primary" :disabled="!listCurrent" @click="open()">登记绩效输入</a-button>
    </div>
    <a-table row-key="id" :columns="columns" :data-source="records" :loading="listLoading" :pagination="false" :scroll="{ x: 1020 }"
      :locale="{ emptyText: '本核算月暂无绩效输入' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'person'">{{ record.employee_name }}<br><span class="muted">{{ record.employee_no ?? '任用待补齐' }}</span></template>
        <template v-else-if="column.key === 'binding'">{{ record.binding_label ?? '方案待补齐' }}</template>
        <template v-else-if="column.key === 'period'">{{ dateLabel(record.business_period_start, record.business_period_end) }}</template>
        <template v-else-if="column.key === 'status'">
          <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : record.status_code === 'INCOMPLETE' ? 'warning' : 'default'">
            {{ statuses[record.status_code] }} · V{{ record.revision_no }}
          </a-tag>
          <p v-if="record.incomplete_reason" class="muted performance-missing">{{ missingLabel(record.incomplete_reason) }}</p>
          <p v-if="sourceNeedsReview(record)" class="muted performance-missing">{{ sourceReviewLabel(record) }}</p>
        </template>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" @click="details = record">查看依据</a-button>
          <a-button v-if="record.is_latest" type="link" size="small" :disabled="!listCurrent" @click="open(record)">更正</a-button>
          <a-popconfirm v-if="record.is_latest && record.status_code === 'DRAFT' && !sourceNeedsReview(record)"
            title="确认此绩效输入版本？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
            <a-button type="link" size="small" :disabled="!listCurrent" :loading="confirming === record.id">确认绩效输入</a-button>
          </a-popconfirm>
        </div>
      </template>
    </a-table>
  </section>

  <a-modal wrap-class-name="business-dialog" :open="editor" :title="previous ? '更正绩效输入' : '登记绩效输入'" ok-text="保存绩效输入" cancel-text="取消"
    :width="760" :mask-closable="false" :keyboard="!saving" :confirm-loading="saving" :ok-button-props="{ disabled: optionsLoading }"
    @ok="save" @cancel="closeEditor">
    <a-alert v-if="formError || optionsError" class="business-alert" type="error" show-icon role="alert" :message="formError || optionsError" />
    <a-alert v-if="correctionWarning" class="business-alert" type="warning" show-icon :message="correctionWarning" />
    <a-form layout="vertical" :disabled="saving" @submit="save">
      <div class="business-grid">
        <a-form-item label="业绩开始日" html-for="performance-start" required>
          <a-input id="performance-start" v-model:value="draft.start" type="date" :disabled="!!previous" @change="resetEmployeeSources" />
        </a-form-item>
        <a-form-item label="业绩截止日（不含）" html-for="performance-end" required>
          <a-input id="performance-end" v-model:value="draft.end" type="date" :disabled="!!previous" @change="resetEmployeeSources" />
        </a-form-item>
        <a-form-item label="员工" html-for="performance-employee" required>
          <a-select id="performance-employee" v-model:value="draft.employeeId" aria-label="员工" show-search option-filter-prop="label"
            :options="choices(options?.employees)" :disabled="!!previous" :loading="optionsLoading" :get-popup-container="popup"
            placeholder="选择员工" @change="resetEmployeeSources" />
        </a-form-item>
        <a-form-item label="归属任用" html-for="performance-employment">
          <a-select id="performance-employment" v-model:value="draft.employmentId" aria-label="归属任用" allow-clear
            :options="choices(options?.employments)" :disabled="!draft.employeeId || !!previous?.employment_id || optionsLoading"
            :get-popup-container="popup" placeholder="选择业绩发生时的任用" />
        </a-form-item>
      </div>
      <a-form-item label="绩效适用方案" html-for="performance-binding">
        <a-select id="performance-binding" v-model:value="draft.bindingId" aria-label="绩效适用方案" show-search option-filter-prop="label"
          :allow-clear="!previous?.member_plan_id" :options="choices(options?.bindings)" :disabled="!draft.employeeId || optionsLoading"
          :get-popup-container="popup" placeholder="选择已确认的范围、角色及版本" @change="resetBindingSources" />
        <div v-if="binding?.inputs.length" class="muted performance-required">方案所需指标 {{ binding.inputs.map(item => metricLabel(item.code)).join('、') }}</div>
      </a-form-item>
      <template v-if="binding?.scope === 'MANAGED_PROJECTS'">
        <a-form-item label="管理项目覆盖" html-for="performance-managed" extra="选择该角色实际覆盖的项目，分别固定每个品牌的来源版本。">
          <a-select id="performance-managed" :value="draft.managedIds" aria-label="管理项目覆盖" mode="multiple"
            :options="(options?.managed_projects ?? []).map(item => ({ value: item.id, label: `${item.label} · ${dateLabel(item.covered_from, item.covered_to)}` }))"
            :disabled="optionsLoading" :get-popup-container="popup" placeholder="选择管理项目" @change="selectManagedProjects" />
        </a-form-item>
        <section v-for="project in chosenProjects" :key="project.id" class="performance-coverage" :aria-label="`${project.label}来源`">
          <h3>{{ project.label }}</h3><p class="muted">{{ dateLabel(project.covered_from, project.covered_to) }}（不含截止日）</p>
          <div v-if="needsMonthlyMetric || needsTarget" class="business-grid">
            <a-form-item v-if="needsMonthlyMetric" label="月度经营版本" :html-for="`managed-metric-${project.id}`"
              :validate-status="project.monthly_metric_requires_no_live_review || project.monthly_metric_requires_live_fact_review ? 'warning' : undefined"
              :help="project.monthly_metric_requires_no_live_review || project.monthly_metric_requires_live_fact_review ? monthlyRollupReviewMessage : undefined">
              <a-select :id="`managed-metric-${project.id}`" :aria-label="`${project.label}月度经营版本`" allow-clear
                :value="draft.managed[project.id]?.monthlyMetricId" :options="choices(project.monthly_metrics)" :disabled="optionsLoading" :get-popup-container="popup"
                placeholder="选择当前确认经营数据" @change="setManagedSource(project.id, 'monthlyMetricId', $event)" />
            </a-form-item>
            <a-form-item v-if="needsTarget" label="月度目标版本" :html-for="`managed-target-${project.id}`">
              <a-select :id="`managed-target-${project.id}`" :aria-label="`${project.label}月度目标版本`" allow-clear
                :value="draft.managed[project.id]?.targetId" :options="choices(project.targets)" :disabled="optionsLoading" :get-popup-container="popup"
                placeholder="选择当前确认目标" @change="setManagedSource(project.id, 'targetId', $event)" />
            </a-form-item>
          </div>
        </section>
      </template>
      <template v-else-if="binding">
        <a-form-item label="已确认成员关系" html-for="performance-member">
          <a-select id="performance-member" v-model:value="draft.memberId" aria-label="已确认成员关系" allow-clear
            :options="choices(options?.members)" :get-popup-container="popup" :loading="optionsLoading" placeholder="选择员工在此范围内的角色"
            @change="draft.attributionIds = []" />
        </a-form-item>
        <a-form-item v-if="binding.scope === 'ROOM' && needsAttribution" label="个人归因版本" html-for="performance-attribution"
          :extra="requestedCodes.has('session_interval_roi') ? '该方案须选择一个已确认的实播经营区间。' : undefined">
          <a-select id="performance-attribution" v-model:value="draft.attributionIds" aria-label="个人归因版本" mode="multiple" show-search
            option-filter-prop="label" :disabled="!draft.memberId || optionsLoading" :options="choices(options?.attributions)"
            :get-popup-container="popup" placeholder="选择当前确认的参与区间归因" />
        </a-form-item>
        <section v-if="binding.scope === 'PROJECT' && needsSettlement" class="performance-coverage" aria-label="品牌结款核对">
          <h3>品牌结款核对</h3>
          <a-alert v-if="!fullSettlementMonth" class="business-alert" type="warning" show-icon
            message="选择完整业务月后，才能核对可采用的品牌结款来源。" />
          <template v-else>
            <a-form-item label="确认结款来源" html-for="performance-settlement"
              extra="按结款单的业务月核对品牌整月覆盖，结算月可不同。">
              <a-select id="performance-settlement" :value="draft.settlementFeedbackId" aria-label="确认结款来源"
                :options="choices(settlementOptions)" :loading="optionsLoading" :disabled="optionsLoading" allow-clear show-search
                option-filter-prop="label" :get-popup-container="popup" placeholder="选择已确认结款单"
                not-found-content="当前品牌业务月暂无可采用的确认结款单" @update:value="setSettlementFeedback" />
            </a-form-item>
            <a-form-item v-if="draft.settlementFeedbackId" label="结款覆盖说明" html-for="performance-settlement-coverage" required
              extra="说明这份结款单为何覆盖该品牌的完整业务月。">
              <a-textarea id="performance-settlement-coverage" v-model:value="draft.settlementCoverageNote" :maxlength="2000" :rows="2" />
            </a-form-item>
            <p v-if="!optionsLoading && !settlementOptions.length" class="muted">可先在财务来源与违规核对并确认本品牌的结款回单。</p>
          </template>
        </section>
        <div v-if="needsMonthlyMetric || needsTarget" class="business-grid">
          <a-form-item v-if="needsMonthlyMetric" label="品牌月度经营版本" html-for="performance-metric"
            :validate-status="options?.monthly_metric_requires_no_live_review || options?.monthly_metric_requires_live_fact_review ? 'warning' : undefined"
            :help="options?.monthly_metric_requires_no_live_review || options?.monthly_metric_requires_live_fact_review ? monthlyRollupReviewMessage : undefined">
            <a-select id="performance-metric" v-model:value="draft.monthlyMetricId" aria-label="品牌月度经营版本" allow-clear
              :options="choices(options?.monthly_metrics)" :disabled="optionsLoading" :get-popup-container="popup" placeholder="选择当前确认经营数据" />
          </a-form-item>
          <a-form-item v-if="needsTarget" label="品牌月度目标版本" html-for="performance-target">
            <a-select id="performance-target" v-model:value="draft.targetId" aria-label="品牌月度目标版本" allow-clear
              :options="choices(options?.targets)" :disabled="optionsLoading" :get-popup-container="popup" placeholder="选择当前确认目标" />
          </a-form-item>
        </div>
      </template>
      <a-form-item label="来源说明" html-for="performance-reference">
        <a-input id="performance-reference" v-model:value="draft.reference" :maxlength="255" placeholder="可填写核对依据或单据编号" />
      </a-form-item>
      <a-form-item v-if="previous" label="更正原因" html-for="performance-reason" required>
        <a-textarea id="performance-reason" v-model:value="draft.reason" :rows="2" :maxlength="2000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :open="!!details" title="绩效输入依据" :width="680" :footer="null" @cancel="details = undefined">
    <template v-if="details">
      <a-descriptions :column="1" size="small">
        <a-descriptions-item label="员工及任用">{{ details.employee_name }} · {{ details.employee_no ?? '任用待补齐' }}</a-descriptions-item>
        <a-descriptions-item label="适用方案">{{ details.binding_label ?? '待补齐' }}</a-descriptions-item>
        <a-descriptions-item label="输入版本">V{{ details.revision_no }} · {{ statuses[details.status_code] }}</a-descriptions-item>
        <a-descriptions-item v-if="details.source_reference" label="来源说明">{{ details.source_reference }}</a-descriptions-item>
        <a-descriptions-item v-if="details.monthly_metric_revision" label="品牌经营版本">V{{ details.monthly_metric_revision }} · #{{ details.monthly_metric_id }}</a-descriptions-item>
        <a-descriptions-item v-if="details.target_revision" label="品牌目标版本">V{{ details.target_revision }} · #{{ details.target_id }}</a-descriptions-item>
        <a-descriptions-item v-if="details.settlement_coverage_note" label="结款覆盖说明">{{ details.settlement_coverage_note }}</a-descriptions-item>
        <a-descriptions-item v-for="item in detailValues" :key="item.label" :label="item.label">{{ item.value }}</a-descriptions-item>
      </a-descriptions>
      <a-alert v-if="details.incomplete_reason" type="warning" show-icon :message="`待补齐 ${missingLabel(details.incomplete_reason)}`" />
      <a-alert v-if="details.stale_settlement_feedback_ids?.length" class="business-alert" type="warning" show-icon
        message="原结款来源已有确认更正，请在绩效输入中更正后继续核算。" />
      <ul v-if="details.sources.length" class="business-list" aria-label="实际采用的来源明细">
        <li v-for="line in details.sources" :key="line.id">
          <strong>{{ sourceLabels[line.kind] ?? line.kind }}<template v-if="line.project_name"> · {{ line.project_name }}</template></strong>
          <span v-if="line.source_id"> · V{{ line.source_revision }} · #{{ line.source_id }}</span>
          <span v-if="line.metric_code"> · {{ metricLabel(line.metric_code) }} {{ line.adopted_value }} {{ line.kind === 'PROJECT_SETTLEMENT' && line.unit_code === 'CNY' ? '元' : line.unit_code }}</span>
          <div v-if="line.kind === 'PROJECT_SETTLEMENT'" class="muted performance-missing">
            <span v-if="line.financial_record_key">单据 {{ line.financial_record_key }}</span>
            <span v-if="line.business_period_month"> · 业务月 {{ line.business_period_month.slice(0, 7) }}</span>
            <span v-if="line.settlement_period_month"> · 结算月 {{ line.settlement_period_month.slice(0, 7) }}</span>
          </div>
          <span v-if="line.covered_from && line.covered_to" class="muted"> · {{ dateLabel(line.covered_from, line.covered_to) }}（不含截止日）</span>
        </li>
      </ul>
    </template>
  </a-modal>
</template>

<style scoped>
.performance-actions { margin-bottom: 12px; }
.performance-missing { margin: 4px 0 0; overflow-wrap: anywhere; }
.performance-required { margin-top: 4px; }
.performance-coverage { margin-bottom: 12px; padding: 12px 12px 0; border: 1px solid var(--line); border-radius: var(--radius); }
.performance-coverage h3 { margin: 0 0 4px; font-size: 14px; }
</style>
