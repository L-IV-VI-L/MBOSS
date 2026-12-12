<script setup lang="ts">
/** 核对应发与单位社保，向项目交付已确认的人员成本版本。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import MonthlyResultExport from './MonthlyResultExport.vue'
import './records.css'

interface Choice { id: number; label: string }
interface Cost {
  id: number; employee_id: number; employee_name: string; period_month: string; department_name: string | null
  cost_amount: string | null; status_code: string; revision_no: number; incomplete_reason: string | null; is_latest: boolean
}
interface Context {
  items: Cost[]; employees: Choice[]; payrolls: Choice[]; social_inputs: (Choice & { employer_amount: string | null })[]; employments: Choice[]
  export_departments?: Choice[]
}
interface Details extends Cost {
  request: { payroll_ids: number[]; social_id: number | null; allocations: [number, string, string][] }
  lines: { id: number; component: string; employment_no: string | null; amount: string; basis_reference: string | null; source_id: number }[]
}

const PATH = '/api/preview/employee-costs/'
const columns = [{ title: '员工', key: 'employee', width: 160 }, { title: '成本归属部门', key: 'department', width: 165 },
  { title: '人员成本', key: 'amount', width: 125 }, { title: '版本状态', key: 'status', width: 240 }, { title: '操作', key: 'actions', width: 200 }]
const statuses: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待处理', CONFIRMED: '已确认', VOID: '已作废' }
const month = ref('')
const appliedMonth = ref('')
const context = ref<Context>()
const options = ref<Context>()
const loading = ref(false)
const loadingSources = ref(false)
const saving = ref(false)
const confirming = ref<number>()
const error = ref('')
const editorError = ref('')
const notice = ref('')
const editor = ref(false)
const previous = ref<Cost>()
const details = ref<Details>()
const draft = reactive({ employeeId: undefined as number | undefined, payrollIds: [] as number[], socialId: undefined as number | undefined,
  reason: '', allocations: {} as Record<number, { amount: string; basis: string }> })
let sequence = 0
let sourceSequence = 0

const ready = computed(() => !!appliedMonth.value && appliedMonth.value === month.value)
const exportVersions = computed(() => (context.value?.items ?? []).filter(item => item.status_code === 'CONFIRMED').map(item => ({
  id: item.id, label: `${item.employee_name} · ${item.department_name ?? '跨部门归集'} · V${item.revision_no} · #${item.id}`,
})))
const needsSplit = computed(() => !!draft.socialId && (options.value?.employments.length ?? 0) > 1)
const social = computed(() => options.value?.social_inputs.find(item => item.id === draft.socialId))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const selectOptions = (rows: Choice[] = []) => rows.map(row => ({ value: row.id, label: row.label }))

async function reload() {
  if (!month.value) return
  const current = month.value
  const id = ++sequence
  loading.value = true
  error.value = ''
  try {
    const result = await request<Context>(`${PATH}?${new URLSearchParams({ period_month: `${current}-01` })}`)
    if (id === sequence) { context.value = result; appliedMonth.value = current }
  } catch (failure) { if (id === sequence) error.value = errorMessage(failure) }
  finally { if (id === sequence) loading.value = false }
}

async function loadSources() {
  const id = ++sourceSequence
  options.value = undefined
  if (!editor.value || !draft.employeeId) { loadingSources.value = false; return }
  loadingSources.value = true
  try {
    const params = new URLSearchParams({ period_month: `${appliedMonth.value}-01`, employee_id: String(draft.employeeId) })
    const result = await request<Context>(`${PATH}?${params}`)
    if (id !== sourceSequence) return
    draft.allocations = Object.fromEntries(result.employments.map(row => [row.id, draft.allocations[row.id] ?? { amount: '', basis: '' }]))
    draft.payrollIds = draft.payrollIds.filter(selected => result.payrolls.some(row => row.id === selected))
    if (!result.social_inputs.some(row => row.id === draft.socialId)) draft.socialId = undefined
    options.value = result
  } catch (failure) { if (id === sourceSequence) editorError.value = errorMessage(failure) }
  finally { if (id === sourceSequence) loadingSources.value = false }
}

watch(() => [editor.value, draft.employeeId], loadSources)
onMounted(async () => {
  try { month.value = (await request<{ target_month: string }>('/api/preview/options/')).target_month.slice(0, 7); await reload() }
  catch (failure) { error.value = errorMessage(failure) }
})

function resetSources() {
  Object.assign(draft, { payrollIds: [], socialId: undefined, allocations: {} })
}

async function open(row?: Cost) {
  if (!ready.value) return
  error.value = ''
  try {
    const saved = row ? await request<Details>(`${PATH}${row.id}/`) : undefined
    Object.assign(draft, { employeeId: row?.employee_id, payrollIds: saved?.request.payroll_ids ?? [],
      socialId: saved?.request.social_id ?? undefined, reason: '', allocations: Object.fromEntries(
        (saved?.request.allocations ?? []).map(([job, amount, basis]) => [job, { amount, basis }])),
    })
    previous.value = row
    editorError.value = ''
    notice.value = ''
    editor.value = true
  } catch (failure) { error.value = errorMessage(failure) }
}

async function save() {
  if (saving.value || loadingSources.value || !ready.value) return
  editorError.value = ''
  if (!draft.employeeId || (previous.value && !draft.reason.trim())) { editorError.value = '请选择员工，更正时填写原因。'; return }
  const allocations = (needsSplit.value ? options.value?.employments ?? [] : []).flatMap(row => {
    const value = draft.allocations[row.id]
    if (!value || (!value.amount.trim() && !value.basis.trim())) return []
    return [{ employment_id: row.id, amount: value.amount.trim(), basis_reference: value.basis.trim() }]
  })
  if (allocations.some(row => !row.amount || !row.basis_reference)) {
    editorError.value = '已填写的单位社保拆分需要金额及确认依据。'; return
  }
  saving.value = true
  try {
    const result = await request<Cost>(PATH, 'POST', { employee_id: draft.employeeId, period_month: `${appliedMonth.value}-01`,
      payroll_record_ids: draft.payrollIds, social_input_id: draft.socialId, employer_allocations: allocations,
      supersedes_id: previous.value?.id, correction_reason: draft.reason.trim() || undefined })
    editor.value = false
    notice.value = result.status_code === 'INCOMPLETE' ? '已保存待处理成本。' : '人员成本已保存，等待确认。'
    await reload()
  } catch (failure) { editorError.value = errorMessage(failure) }
  finally { saving.value = false }
}

async function confirm(row: Cost) {
  if (confirming.value || !ready.value) return
  confirming.value = row.id
  error.value = ''
  try { await request(`${PATH}${row.id}/confirm/`, 'POST', {}); notice.value = '人员成本已确认，可用于项目分摊。'; await reload() }
  catch (failure) { error.value = errorMessage(failure) }
  finally { confirming.value = undefined }
}

async function showDetails(row: Cost) {
  error.value = ''
  try { details.value = await request<Details>(`${PATH}${row.id}/`) }
  catch (failure) { error.value = errorMessage(failure) }
}
</script>

<template>
  <div class="page-heading"><h1>人员成本</h1></div>
  <a-alert v-if="error" type="error" class="business-alert" role="alert" show-icon :message="error" />
  <a-alert v-if="notice" type="success" class="business-alert" role="status" show-icon :message="notice" />
  <a-form class="business-panel business-row" layout="vertical" @submit="reload">
    <a-form-item label="成本月份" html-for="employee-cost-month"><a-input id="employee-cost-month" v-model:value="month" type="month" /></a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :loading="loading">查询人员成本</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="人员成本版本">
    <div class="business-actions cost-actions">
      <a-button type="primary" :disabled="!ready" @click="open()">登记人员成本</a-button>
      <MonthlyResultExport kind="cost" :month="appliedMonth" :versions="exportVersions" :departments="context?.export_departments" :disabled="!ready || loading" />
    </div>
    <a-table row-key="id" :columns="columns" :data-source="context?.items ?? []" :loading="loading" :pagination="false" :scroll="{ x: 890 }"
      :locale="{ emptyText: '本月暂无人员成本' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'employee'">{{ record.employee_name }}</template>
        <template v-else-if="column.key === 'department'">{{ record.department_name ?? '暂无单一归属部门' }}</template>
        <template v-else-if="column.key === 'amount'">{{ record.cost_amount === null ? '待处理' : `¥${record.cost_amount}` }}</template>
        <template v-else-if="column.key === 'status'">
          <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : record.status_code === 'INCOMPLETE' ? 'warning' : 'default'">{{ statuses[record.status_code] }} · V{{ record.revision_no }}</a-tag>
          <div v-if="record.incomplete_reason" class="muted">{{ record.incomplete_reason }}</div>
        </template>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" @click="showDetails(record)">查看成本依据</a-button>
          <a-button v-if="record.is_latest" type="link" size="small" :disabled="!ready" @click="open(record)">更正</a-button>
          <a-popconfirm v-if="record.is_latest && record.status_code === 'DRAFT'" title="确认此人员成本版本？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
            <a-button type="link" size="small" :disabled="!ready" :loading="confirming === record.id">确认成本</a-button>
          </a-popconfirm>
        </div>
      </template>
    </a-table>
  </section>

  <a-modal :open="editor" :title="previous ? '更正人员成本' : '登记人员成本'" ok-text="保存成本" :width="680"
    :confirm-loading="saving" :ok-button-props="{ disabled: loadingSources }" :mask-closable="false" :keyboard="!saving" @ok="save" @cancel="!saving && (editor = false)">
    <a-alert v-if="editorError" type="error" class="business-alert" role="alert" show-icon :message="editorError" />
    <a-form layout="vertical" :disabled="saving" @submit="save">
      <a-form-item label="成本员工" html-for="employee-cost-person" required>
        <a-select id="employee-cost-person" v-model:value="draft.employeeId" aria-label="成本员工" show-search option-filter-prop="label"
          :disabled="!!previous" :options="selectOptions(context?.employees)" :get-popup-container="popup" @change="resetSources" />
      </a-form-item>
      <a-form-item label="已确认应发工资" html-for="employee-cost-payroll" extra="选择本月纳入成本的各任用应发版本。">
        <a-select id="employee-cost-payroll" v-model:value="draft.payrollIds" aria-label="已确认应发工资" mode="multiple" show-search option-filter-prop="label"
          :disabled="!draft.employeeId || loadingSources" :options="selectOptions(options?.payrolls)" :get-popup-container="popup" />
      </a-form-item>
      <a-form-item label="单位社保账单" html-for="employee-cost-social">
        <a-select id="employee-cost-social" v-model:value="draft.socialId" aria-label="单位社保账单" allow-clear
          :disabled="!draft.employeeId || loadingSources" :options="selectOptions(options?.social_inputs)" :get-popup-container="popup" />
      </a-form-item>
      <section v-if="needsSplit" aria-label="单位社保拆分">
        <p>该员工本月有多次任用。请填写各任用的单位社保分配金额与确认依据，合计须等于账单{{ social?.employer_amount ? ` ¥${social.employer_amount}` : '' }}。</p>
        <template v-for="job in options?.employments" :key="job.id">
          <div v-if="draft.allocations[job.id]" class="cost-split">
            <h3>{{ job.label }}</h3>
            <div class="business-grid">
              <a-form-item label="单位社保金额（元）" :html-for="`employee-cost-share-${job.id}`">
                <a-input :id="`employee-cost-share-${job.id}`" v-model:value="draft.allocations[job.id]!.amount" inputmode="decimal" />
              </a-form-item>
              <a-form-item label="确认依据" :html-for="`employee-cost-basis-${job.id}`">
                <a-input :id="`employee-cost-basis-${job.id}`" v-model:value="draft.allocations[job.id]!.basis" :maxlength="2000" />
              </a-form-item>
            </div>
          </div>
        </template>
      </section>
      <a-form-item v-if="previous" label="更正原因" html-for="employee-cost-reason" required>
        <a-textarea id="employee-cost-reason" v-model:value="draft.reason" :rows="2" :maxlength="2000" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal :open="!!details" title="人员成本依据" :footer="null" @cancel="details = undefined">
    <template v-if="details">
      <p>{{ details.employee_name }} · {{ details.period_month.slice(0, 7) }} · V{{ details.revision_no }}</p>
      <p>成本合计 {{ details.cost_amount === null ? '待处理' : `¥${details.cost_amount}` }}</p>
      <ul v-if="details.lines.length" class="business-list" aria-label="人员成本明细">
        <li v-for="line in details.lines" :key="line.id">
          <strong>{{ line.component }} · ¥{{ line.amount }}</strong><span class="muted"> · {{ line.employment_no ?? '人员月' }} · 来源 #{{ line.source_id }}</span>
          <div v-if="line.basis_reference">{{ line.basis_reference }}</div>
        </li>
      </ul>
    </template>
  </a-modal>
</template>

<style scoped>
.cost-actions { margin-bottom: 12px; }
.cost-split { margin-bottom: 12px; padding: 12px 12px 0; border: 1px solid var(--line); border-radius: var(--radius); }
.cost-split h3 { margin: 0 0 4px; font-size: 14px; }
</style>
