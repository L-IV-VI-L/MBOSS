<script setup lang="ts">
/** 录入专项事实、关联事实日的任用，并按版本确认。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import './records.css'

interface Choice { value: string | number; label: string }
interface Employment { id: number; employee_id: number; name: string; employee_no: string }
interface Catalog {
  today: string
  event_types: Choice[]
  source_systems: Choice[]
  employments: Employment[]
  employees: { id: number; name: string }[]
}
interface EventRecord {
  id: number
  status_code: string
  event_type_code: string
  occurred_on: string
  period_month: string
  revision_no: number
  source_system_code: string
  source_record_key: string
  source_version_key: string
  source_line_key: string
  source_reference: string | null
  recruited_employment_id: number | null
  recruiter_employee_id: number | null
  beneficiary_employment_id: number | null
  recruited_name: string | null
  recruiter_name: string | null
  beneficiary_name: string | null
  milestone_days: number | null
  recruitment_grade_code: string | null
  event_description: string | null
  correction_reason: string | null
  received_reward_amount: string | null
  project_expense_amount: string | null
  pool_amount: string | null
  manual_amount: string | null
  is_latest: boolean
  is_effective: boolean
}

const columns = [
  { key: 'kind', title: '专项', width: 170 },
  { key: 'date', dataIndex: 'occurred_on', title: '事实发生日', width: 115 },
  { key: 'owner', title: '人员与归属', width: 160 },
  { key: 'source', title: '来源版本', width: 175 },
  { key: 'amount', title: '来源金额（元）', width: 180 },
  { key: 'status', title: '状态', width: 115 },
  { key: 'actions', title: '操作', width: 150 },
]
const statuses: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废' }
const milestones = [30, 60, 180].map(days => ({ value: days, label: days + ' 天' }))
const financeFields = [
  { key: 'received', label: '政策奖励到账' },
  { key: 'expense', label: '相关项目支出' },
  { key: 'pool', label: '来源奖励池' },
] as const

const catalog = ref<Catalog>()
const employmentChoices = ref<Employment[]>([])
const month = ref('')
const records = ref<EventRecord[]>([])
const loading = ref(false)
const loadingEmployments = ref(false)
const saving = ref(false)
const loadError = ref('')
const formError = ref('')
const employmentError = ref('')
const success = ref('')
const editing = ref(false)
const previous = ref<EventRecord>()
const confirming = ref<EventRecord>()
let listGeneration = 0
let optionsGeneration = 0

function blank() {
  return {
    type: 'MANUAL', occurredOn: catalog.value?.today ?? '', month: month.value, system: 'MANUAL',
    record: '', version: '1', line: 'ROOT', reference: '', description: '', reason: '',
    recruited: undefined as number | undefined, recruiter: undefined as number | undefined,
    beneficiary: undefined as number | undefined, milestone: undefined as number | undefined,
    grade: '', received: '', expense: '', pool: '', manual: '',
  }
}

const draft = reactive(blank())
const isMilestone = computed(() => draft.type === 'RECRUITMENT_MILESTONE')
const isRecruitment = computed(() => isMilestone.value || draft.type === 'RECRUITMENT_OPTIMIZATION')
const isFinance = computed(() => draft.type === 'FINANCE_REWARD')
const employments = computed(() => employmentChoices.value.map(job => ({
  value: job.id, label: job.name + ' · ' + job.employee_no,
})))
const beneficiaries = computed(() => employments.value.filter(item =>
  !isRecruitment.value || !draft.recruiter || employmentChoices.value.some(job => job.id === item.value && job.employee_id === draft.recruiter),
))
const employees = computed(() => catalog.value?.employees.map(employee => ({
  value: employee.id, label: employee.name,
})) ?? [])
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

async function loadRecords() {
  if (!month.value) return
  const generation = ++listGeneration
  loading.value = true
  loadError.value = ''
  try {
    const query = new URLSearchParams({ period_month: month.value + '-01' })
    const data = await request<{ items: EventRecord[] }>('/api/preview/special-events/?' + query)
    if (generation === listGeneration) records.value = data.items
  } catch (failure) {
    if (generation === listGeneration) {
      records.value = []
      loadError.value = errorMessage(failure)
    }
  } finally {
    if (generation === listGeneration) loading.value = false
  }
}

async function initialize() {
  loading.value = true
  loadError.value = ''
  try {
    catalog.value = await request<Catalog>('/api/preview/special-event-options/')
    month.value = catalog.value.today.slice(0, 7)
    await loadRecords()
  } catch (failure) {
    loadError.value = errorMessage(failure)
  } finally {
    loading.value = false
  }
}

async function loadEmployments(day: string) {
  const generation = ++optionsGeneration
  employmentError.value = ''
  employmentChoices.value = []
  loadingEmployments.value = Boolean(day)
  if (!day) return
  try {
    const query = new URLSearchParams({ occurred_on: day })
    const options = await request<Catalog>('/api/preview/special-event-options/?' + query)
    if (generation !== optionsGeneration) return
    employmentChoices.value = options.employments
    if (!(previous.value && isMilestone.value) && !options.employments.some(job => job.id === draft.recruited)) {
      draft.recruited = undefined
    }
    if (!options.employments.some(job => job.id === draft.beneficiary)) draft.beneficiary = undefined
  } catch (failure) {
    if (generation === optionsGeneration) employmentError.value = errorMessage(failure)
  } finally {
    if (generation === optionsGeneration) loadingEmployments.value = false
  }
}

function changeDay(day: string) {
  draft.occurredOn = day
  void loadEmployments(day)
}

function changeRecruiter(employeeId: number) {
  draft.recruiter = employeeId
  if (draft.beneficiary && !beneficiaries.value.some(item => item.value === draft.beneficiary)) draft.beneficiary = undefined
}

function open(record?: EventRecord) {
  previous.value = record
  Object.assign(draft, blank(), record ? {
    type: record.event_type_code, occurredOn: record.occurred_on, month: record.period_month.slice(0, 7),
    system: record.source_system_code, record: record.source_record_key, line: record.source_line_key, version: '',
    reference: record.source_reference ?? '', description: record.event_description ?? '',
    recruited: record.recruited_employment_id ?? undefined, recruiter: record.recruiter_employee_id ?? undefined,
    beneficiary: record.beneficiary_employment_id ?? undefined, milestone: record.milestone_days ?? undefined,
    grade: record.recruitment_grade_code ?? '', received: record.received_reward_amount ?? '',
    expense: record.project_expense_amount ?? '', pool: record.pool_amount ?? '', manual: record.manual_amount ?? '',
  } : {})
  success.value = ''
  formError.value = ''
  editing.value = true
  void loadEmployments(draft.occurredOn)
}

function close() {
  if (saving.value) return
  optionsGeneration += 1
  editing.value = false
}

function amount(value: string, label: string, signed = false) {
  const trimmed = value.trim()
  if (!trimmed) return undefined
  const pattern = signed ? /^-?\d{1,16}(?:\.\d{1,2})?$/ : /^\d{1,16}(?:\.\d{1,2})?$/
  if (!pattern.test(trimmed)) throw new Error(label + '须使用最多两位小数的有效金额。')
  return trimmed
}

function statusLabel(record: EventRecord) {
  if (!record.is_latest && !record.is_effective) return '历史版本'
  if (!record.is_latest && record.is_effective) return '当前已确认'
  return statuses[record.status_code] ?? record.status_code
}

async function save() {
  if (saving.value || loadingEmployments.value) return
  saving.value = true
  formError.value = ''
  try {
    if (!draft.occurredOn || !draft.month || !draft.record.trim() || !draft.line.trim() || !draft.version.trim()) {
      throw new Error('请填写事实发生日、归属月和完整的来源编号。')
    }
    if (isMilestone.value && (!draft.recruited || !draft.milestone)) throw new Error('请选择被招聘任用及里程碑阶段。')
    if (previous.value && !draft.reason.trim()) throw new Error('请填写更正原因。')
    const result = await request<{ status_code: string }>('/api/preview/special-events/', 'POST', {
      event_type_code: draft.type, occurred_on: draft.occurredOn, period_month: draft.month + '-01',
      source_system_code: draft.system, source_record_key: draft.record.trim(), source_version_key: draft.version.trim(),
      source_line_key: draft.line.trim(), source_reference: draft.reference.trim() || undefined,
      event_description: draft.description.trim() || undefined,
      recruited_employment_id: isRecruitment.value ? draft.recruited : undefined,
      recruiter_employee_id: isRecruitment.value ? draft.recruiter : undefined,
      beneficiary_employment_id: isFinance.value ? undefined : draft.beneficiary,
      milestone_days: isMilestone.value ? draft.milestone : undefined,
      recruitment_grade_code: isRecruitment.value ? draft.grade.trim() || undefined : undefined,
      received_reward_amount: isFinance.value ? amount(draft.received, '政策奖励到账') : undefined,
      project_expense_amount: isFinance.value ? amount(draft.expense, '相关项目支出') : undefined,
      pool_amount: isFinance.value ? amount(draft.pool, '来源奖励池', true) : undefined,
      manual_amount: !isFinance.value ? amount(draft.manual, '建议金额', true) : undefined,
      supersedes_id: previous.value?.id, correction_reason: previous.value ? draft.reason.trim() : undefined,
    })
    month.value = draft.month
    editing.value = false
    success.value = '专项事实已保存 · ' + (statuses[result.status_code] ?? result.status_code)
    await loadRecords()
  } catch (failure) {
    formError.value = failure instanceof Error && failure.constructor === Error ? failure.message : errorMessage(failure)
  } finally {
    saving.value = false
  }
}

function openConfirm(record: EventRecord) {
  formError.value = ''
  success.value = ''
  confirming.value = record
}

async function confirmFact() {
  if (!confirming.value || saving.value) return
  saving.value = true
  formError.value = ''
  try {
    await request('/api/preview/special-events/' + confirming.value.id + '/confirm/', 'POST', {})
    confirming.value = undefined
    success.value = '专项事实已确认。'
    await loadRecords()
  } catch (failure) {
    formError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

onMounted(initialize)
</script>

<template>
  <header class="page-heading special-heading">
    <h1>专项事实</h1>
    <a-button type="primary" :disabled="!catalog || saving" @click="open()">登记专项</a-button>
  </header>
  <a-alert v-if="loadError" class="business-alert" type="error" role="alert" show-icon :message="loadError">
    <template #action><a-button size="small" @click="catalog ? loadRecords() : initialize()">重试</a-button></template>
  </a-alert>
  <a-alert v-if="success" class="business-alert" type="success" role="status" show-icon :message="success" />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="loadRecords">
    <a-form-item label="归属月" html-for="special-month">
      <a-input id="special-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :loading="loading" :disabled="!month">查询专项</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="专项事实记录">
    <a-table row-key="id" :columns="columns" :data-source="records" :loading="loading" size="middle"
      :pagination="{ pageSize: 20, showSizeChanger: false }" :scroll="{ x: 1080 }"
      :locale="{ emptyText: loading ? '正在加载专项事实…' : '所选月份暂无专项事实。' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'kind'">
          {{ catalog?.event_types.find(item => item.value === record.event_type_code)?.label ?? record.event_type_code }}
          <span v-if="record.milestone_days" class="special-detail">{{ record.milestone_days }} 天阶段</span>
        </template>
        <template v-else-if="column.key === 'owner'">
          <span v-if="record.beneficiary_name">归属 {{ record.beneficiary_name }}</span>
          <span v-if="record.recruited_name" class="special-detail">被招聘 {{ record.recruited_name }}</span>
          <span v-if="record.recruiter_name" class="special-detail">招聘归属 {{ record.recruiter_name }}</span>
          <span v-if="!record.beneficiary_name && !record.recruited_name && !record.recruiter_name">—</span>
        </template>
        <template v-else-if="column.key === 'source'">
          {{ record.source_record_key }} · {{ record.source_version_key }}
          <span class="special-detail">修订 V{{ record.revision_no }}</span>
        </template>
        <template v-else-if="column.key === 'amount'">
          <span v-if="record.manual_amount !== null">建议 {{ record.manual_amount }}</span>
          <span v-if="record.received_reward_amount !== null" class="special-detail">到账 {{ record.received_reward_amount }}</span>
          <span v-if="record.project_expense_amount !== null" class="special-detail">支出 {{ record.project_expense_amount }}</span>
          <span v-if="record.pool_amount !== null" class="special-detail">奖励池 {{ record.pool_amount }}</span>
          <span v-if="[record.manual_amount, record.received_reward_amount, record.project_expense_amount, record.pool_amount].every(value => value === null)">—</span>
        </template>
        <a-tag v-else-if="column.key === 'status'" :color="record.is_effective ? 'success' : record.status_code === 'INCOMPLETE' ? 'warning' : 'default'">
          {{ statusLabel(record) }}
        </a-tag>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button v-if="record.is_latest && record.status_code === 'DRAFT'" type="link" size="small" @click="openConfirm(record)">确认事实</a-button>
          <a-button v-if="record.is_latest" type="link" size="small" @click="open(record)">更正</a-button>
        </div>
      </template>
    </a-table>
  </section>

  <a-modal wrap-class-name="business-dialog" :open="editing" :title="previous ? '更正专项事实' : '登记专项'" ok-text="保存" :width="720"
    :confirm-loading="saving" :ok-button-props="{ disabled: loadingEmployments }" :mask-closable="false" :keyboard="!saving" @ok="save" @cancel="close">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <a-alert v-if="employmentError" class="business-alert" type="error" show-icon role="alert" :message="employmentError">
      <template #action><a-button size="small" @click="loadEmployments(draft.occurredOn)">重试加载任用</a-button></template>
    </a-alert>
    <a-form layout="vertical" :disabled="saving" :colon="false" @finish="save">
      <div class="business-grid">
        <a-form-item label="专项类型" html-for="special-kind" required>
          <a-select id="special-kind" v-model:value="draft.type" aria-label="专项类型"
            :disabled="!!previous" :options="catalog?.event_types" :get-popup-container="popupContainer" />
        </a-form-item>
        <a-form-item label="事实发生日" html-for="special-date" required>
          <a-input id="special-date" :value="draft.occurredOn" type="date" @update:value="changeDay" />
        </a-form-item>
        <a-form-item label="归属月" html-for="special-editor-month" required>
          <a-input id="special-editor-month" v-model:value="draft.month" aria-label="归属月" type="month" />
        </a-form-item>
        <a-form-item label="来源系统" html-for="special-source-system" required>
          <a-select id="special-source-system" v-model:value="draft.system" aria-label="来源系统"
            :disabled="!!previous" :options="catalog?.source_systems" :get-popup-container="popupContainer" />
        </a-form-item>
        <a-form-item label="来源记录编号" html-for="special-source-record" required>
          <a-input id="special-source-record" v-model:value="draft.record" :maxlength="128" :disabled="!!previous" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="special-source-version" required>
          <a-input id="special-source-version" v-model:value="draft.version" :maxlength="64" />
        </a-form-item>
        <a-form-item label="来源行" html-for="special-source-line" extra="单条记录保留默认值，多行来源填写对应行号。" required>
          <a-input id="special-source-line" v-model:value="draft.line" :maxlength="64" :disabled="!!previous" />
        </a-form-item>
        <a-form-item label="来源单据或参考" html-for="special-reference">
          <a-input id="special-reference" v-model:value="draft.reference" :maxlength="255" />
        </a-form-item>
        <template v-if="isRecruitment">
          <a-form-item label="被招聘任用" html-for="special-recruited" :required="isMilestone">
            <a-select id="special-recruited" v-model:value="draft.recruited" aria-label="被招聘任用"
              :disabled="loadingEmployments || (!!previous && isMilestone)" :options="employments" show-search option-filter-prop="label"
              :get-popup-container="popupContainer" placeholder="选择事实日的任用" />
          </a-form-item>
          <a-form-item label="招聘归属员工" html-for="special-recruiter">
            <a-select id="special-recruiter" :value="draft.recruiter" aria-label="招聘归属员工"
              :options="employees" show-search option-filter-prop="label" :get-popup-container="popupContainer" @update:value="changeRecruiter" />
          </a-form-item>
          <a-form-item v-if="isMilestone" label="里程碑阶段" html-for="special-milestone" required>
            <a-select id="special-milestone" v-model:value="draft.milestone" aria-label="里程碑阶段"
              :disabled="!!previous" :options="milestones" :get-popup-container="popupContainer" />
          </a-form-item>
          <a-form-item label="招聘岗级" html-for="special-grade">
            <a-input id="special-grade" v-model:value="draft.grade" :maxlength="32" />
          </a-form-item>
        </template>
        <a-form-item v-if="!isFinance" label="归属任用" html-for="special-beneficiary"
          :extra="!loadingEmployments && draft.occurredOn && !beneficiaries.length ? '该日期没有可选任用，可先核对花名册的任用历史。' : undefined">
          <a-select id="special-beneficiary" v-model:value="draft.beneficiary" aria-label="归属任用"
            :disabled="loadingEmployments || !draft.occurredOn" :options="beneficiaries" show-search option-filter-prop="label"
            allow-clear :get-popup-container="popupContainer" placeholder="选择事实日的任用" />
        </a-form-item>
        <template v-if="isFinance">
          <a-form-item v-for="field in financeFields" :key="field.key" :label="field.label" :html-for="'special-' + field.key">
            <a-input :id="'special-' + field.key" v-model:value="draft[field.key]" inputmode="decimal" :maxlength="24" suffix="元" />
          </a-form-item>
        </template>
        <a-form-item v-else label="建议金额" html-for="special-suggested">
          <a-input id="special-suggested" v-model:value="draft.manual" inputmode="decimal" :maxlength="24" suffix="元" />
        </a-form-item>
      </div>
      <a-form-item label="事实说明" html-for="special-description">
        <a-textarea id="special-description" v-model:value="draft.description" :rows="2" :maxlength="4000" />
      </a-form-item>
      <a-form-item v-if="previous" label="更正原因" html-for="special-reason" required>
        <a-textarea id="special-reason" v-model:value="draft.reason" :rows="2" :maxlength="4000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :open="!!confirming" title="确认专项事实" ok-text="确认事实" :confirm-loading="saving"
    :mask-closable="false" :keyboard="!saving" @ok="confirmFact" @cancel="!saving && (confirming = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <template v-if="confirming">
      <p>来源 {{ confirming.source_record_key }} · {{ confirming.source_version_key }} · 修订 V{{ confirming.revision_no }}</p>
      <p v-if="confirming.beneficiary_name">归属员工 {{ confirming.beneficiary_name }}</p>
      <p v-if="confirming.recruited_name || confirming.recruiter_name">
        被招聘员工 {{ confirming.recruited_name ?? '—' }}，招聘归属 {{ confirming.recruiter_name ?? '—' }}
      </p>
      <p v-if="confirming.source_reference">来源参考 {{ confirming.source_reference }}</p>
      <p v-if="confirming.event_description">{{ confirming.event_description }}</p>
      <p v-if="confirming.manual_amount !== null">建议金额 {{ confirming.manual_amount }} 元</p>
      <p v-if="confirming.received_reward_amount !== null">政策奖励到账 {{ confirming.received_reward_amount }} 元</p>
      <p v-if="confirming.project_expense_amount !== null">相关项目支出 {{ confirming.project_expense_amount }} 元</p>
      <p v-if="confirming.pool_amount !== null">来源奖励池 {{ confirming.pool_amount }} 元</p>
    </template>
  </a-modal>
</template>

<style scoped>
.special-heading { justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.special-detail { display: block; color: var(--muted); font-size: 13px; }
</style>
