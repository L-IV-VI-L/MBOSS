<script setup lang="ts">
/** 按员工身份和工资月查询各次任用、当前批次及历史结果。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import PayrollSlipDialog from './PayrollSlipDialog.vue'

interface EmployeeOption { id: number; name: string; employee_nos: string[] }
interface Amount { amount: string | null; count: number; complete: boolean }
interface PayrollGroup {
  batch_kind_code: string; currency_code: string; record_count: number; missing_current_count: number
  gross: Amount; tax: Amount; net: Amount; paid: Amount
}
interface PayrollRecord {
  payroll_id: number; batch_id: number; batch_code: string; batch_revision: number; batch_kind_code: string
  employment_id: number | null; employee_no: string | null; department_name: string | null; currency_code: string
  business_period_start: string; business_period_end: string; version_state_code: 'CURRENT' | 'HISTORICAL' | 'VOID'
  workflow_stage_code: string; gross_amount: string | null; tax_amount: string | null; net_amount: string | null
  paid_amount: string | null; payment_status_code: string | null
}
interface MissingRecord {
  batch_id: number; batch_code: string; batch_revision: number; employment_id: number; employee_no: string | null
  previous_payroll_id: number; previous_batch_revision: number; reason_code: 'MISSING' | 'VOID'
}
interface MonthPayroll {
  employee_id: number; employee_name: string; period_month: string; current_record_count: number
  historical_record_count: number; void_record_count: number; missing_current_count: number
  groups: PayrollGroup[]; records: PayrollRecord[]; missing_current: MissingRecord[]
}

const props = defineProps<{ month: string; disabled?: boolean }>()
const base = '/api/preview/payroll/employee-month/'
const open = ref(false)
const employeeId = ref<number>()
const selectedOption = ref<EmployeeOption>()
const options = ref<EmployeeOption[]>([])
const optionsLoading = ref(false)
const hasMore = ref(false)
const optionsError = ref('')
const result = ref<MonthPayroll>()
const loading = ref(false)
const failure = ref('')
const slipPayrollId = ref<number>()
let optionsRead = 0
let resultRead = 0
let searchTimer: ReturnType<typeof setTimeout> | undefined

const batchKinds: Record<string, string> = { REGULAR: '常规批次', SUPPLEMENT: '补差批次', ADHOC: '独立核算批次' }
const versionNames = { CURRENT: '当前版本', HISTORICAL: '历史版本', VOID: '已作废' }
const stages: Record<string, string> = {
  PENDING_GROSS: '待确认应发', PENDING_TAX: '待有效税额', PENDING_NET: '待确认实发', CONFIRMED_NET: '已确认实发', VOID: '已作废',
}
const paymentNames: Record<string, string> = { RECEIVED: '已接收', SUBMITTED: '已提交', FAILED: '付款失败', PAID: '已付款' }
const amounts = [
  { code: 'gross', label: '已确认应发' }, { code: 'tax', label: '已核对税额' },
  { code: 'net', label: '已确认实发' }, { code: 'paid', label: '已付款回执' },
] as const
const columns = [
  { key: 'employment', title: '任用与归属', width: 175 }, { key: 'batch', title: '工资批次', width: 205 },
  { key: 'state', title: '版本与进度', width: 125 }, { key: 'gross', title: '确认应发', width: 105 },
  { key: 'tax', title: '核对税额', width: 95 }, { key: 'net', title: '确认实发', width: 105 },
  { key: 'paid', title: '付款回执', width: 105 },
]
const choices = computed(() => {
  const selected = selectedOption.value
  const rows = selected && !options.value.some(row => row.id === selected.id) ? [selected, ...options.value] : options.value
  return rows.map(row => ({ value: row.id, label: `${row.name}${row.employee_nos.length ? ` · ${row.employee_nos.join(' / ')}` : ''}` }))
})
const hasRecords = computed(() => !!result.value?.records.length || !!result.value?.missing_current.length)

function setEmployee(value: number | undefined) {
  employeeId.value = value
  selectedOption.value = options.value.find(row => row.id === value) ?? (selectedOption.value?.id === value ? selectedOption.value : undefined)
  resultRead += 1
  result.value = undefined
  failure.value = ''
  loading.value = false
  slipPayrollId.value = undefined
}

function search(value: string, delay = 250) {
  clearTimeout(searchTimer)
  const token = ++optionsRead
  const month = props.month
  options.value = []
  optionsError.value = ''
  hasMore.value = false
  optionsLoading.value = true
  searchTimer = setTimeout(async () => {
    const query = new URLSearchParams({ period_month: `${month}-01`, q: value.trim().slice(0, 128) })
    try {
      const response = await request<{ items: EmployeeOption[]; has_more: boolean }>(`${base}options/?${query}`)
      if (token === optionsRead && open.value) { options.value = response.items; hasMore.value = response.has_more }
    } catch (error) {
      if (token === optionsRead && open.value) optionsError.value = errorMessage(error)
    } finally {
      if (token === optionsRead) optionsLoading.value = false
    }
  }, delay)
}

async function load() {
  if (!employeeId.value || loading.value || !props.month) return
  const token = ++resultRead
  const id = employeeId.value
  const month = `${props.month}-01`
  result.value = undefined
  failure.value = ''
  loading.value = true
  try {
    const response = await request<MonthPayroll>(`${base}?employee_id=${id}&period_month=${month}`)
    if (token === resultRead && open.value && response.employee_id === id && response.period_month === month) result.value = response
  } catch (error) {
    if (token === resultRead && open.value) failure.value = errorMessage(error)
  } finally {
    if (token === resultRead) loading.value = false
  }
}

watch([open, () => props.month], ([visible]) => {
  clearTimeout(searchTimer)
  optionsRead += 1
  setEmployee(undefined)
  if (visible && props.month) search('', 0)
})
onBeforeUnmount(() => clearTimeout(searchTimer))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
</script>

<template>
  <a-button :disabled="disabled || !month" @click="open = true">员工月度工资</a-button>
  <a-modal :open="open" title="员工月度工资" :width="880" wrap-class-name="business-dialog" :mask-closable="false" @cancel="open = false">
    <p class="muted">工资月 {{ month }}</p>
    <a-form class="business-row" layout="vertical" :colon="false" @submit="load">
      <a-form-item label="员工" html-for="month-payroll-employee" required>
        <a-select id="month-payroll-employee" :value="employeeId" aria-label="员工" :options="choices" :filter-option="false"
          :loading="optionsLoading" :get-popup-container="popup" show-search allow-clear placeholder="搜索姓名或任用工号"
          @search="search" @update:value="setEmployee" />
      </a-form-item>
      <a-button class="query-action" type="primary" html-type="submit" :loading="loading" :disabled="!employeeId">查询月度工资</a-button>
    </a-form>
    <p v-if="hasMore" class="muted">请输入姓名或工号缩小候选范围。</p>
    <a-alert v-if="optionsError || failure" class="business-alert" :message="optionsError || failure" type="error" show-icon />
    <template v-if="result">
      <h3>{{ result.employee_name }} · {{ result.period_month.slice(0, 7) }}</h3>
      <p class="muted">当前 {{ result.current_record_count }} 条，历史 {{ result.historical_record_count }} 条，作废 {{ result.void_record_count }} 条</p>
      <a-empty v-if="!hasRecords" description="所选员工在本月暂无工资记录。" />
      <section v-if="result.missing_current_count" class="month-payroll-section" aria-label="当前版待补记录">
        <a-alert type="warning" show-icon :message="`当前批次有 ${result.missing_current_count} 条任用结果待补齐。`" />
        <ul class="business-list">
          <li v-for="gap in result.missing_current" :key="`${gap.batch_id}-${gap.employment_id}`">
            <strong>{{ gap.employee_no ?? '任用 #' + gap.employment_id }} · {{ gap.batch_code }} V{{ gap.batch_revision }}</strong>
            <div class="muted">{{ gap.reason_code === 'VOID' ? '当前结果已作废' : '当前版缺少该任用结果' }} · 前次结果 #{{ gap.previous_payroll_id }}（V{{ gap.previous_batch_revision }}）</div>
          </li>
        </ul>
      </section>
      <section v-if="result.groups.length" class="month-payroll-section" aria-label="本月确认金额">
        <h3>本月确认金额</h3>
        <div class="month-payroll-totals">
          <table>
            <thead><tr><th scope="col">批次类别及币种</th><th v-for="stage in amounts" :key="stage.code" scope="col">{{ stage.label }}</th></tr></thead>
            <tbody>
              <tr v-for="group in result.groups" :key="`${group.batch_kind_code}-${group.currency_code}`">
                <th scope="row">{{ batchKinds[group.batch_kind_code] ?? group.batch_kind_code }} · {{ group.currency_code }}</th>
                <td v-for="stage in amounts" :key="stage.code">
                  <strong>{{ group[stage.code].amount ?? '—' }}</strong>
                  <div class="muted">{{ group[stage.code].count }} / {{ group.record_count + group.missing_current_count }} 条<span v-if="!group[stage.code].complete"> · 未齐</span></div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <section v-if="result.records.length" class="month-payroll-section" aria-label="任用与批次明细">
        <h3>任用与批次明细</h3>
        <a-table row-key="payroll_id" :columns="columns" :data-source="result.records" :scroll="{ x: 910 }"
          size="small" :pagination="result.records.length > 8 ? { pageSize: 8, showSizeChanger: false } : false">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'employment'">
              <strong>{{ record.employee_no ?? '任用待匹配' }}</strong>
              <div v-if="record.department_name" class="muted">{{ record.department_name }}</div>
            </template>
            <template v-else-if="column.key === 'batch'">
              <strong>{{ record.batch_code }} · V{{ record.batch_revision }}</strong>
              <div class="muted">{{ batchKinds[record.batch_kind_code] ?? record.batch_kind_code }} · {{ record.currency_code }}</div>
              <div class="muted">{{ record.business_period_start }} 至 {{ record.business_period_end }} 前</div>
            </template>
            <template v-else-if="column.key === 'state'">
              <a-tag :color="record.version_state_code === 'CURRENT' ? 'blue' : undefined">{{ versionNames[record.version_state_code as keyof typeof versionNames] }}</a-tag>
              <div class="muted">{{ stages[record.workflow_stage_code] }}</div>
              <a-button v-if="record.version_state_code !== 'VOID' && record.workflow_stage_code === 'CONFIRMED_NET'"
                type="link" size="small" @click="slipPayrollId = record.payroll_id">工资核对单</a-button>
            </template>
            <span v-else-if="column.key === 'gross'">{{ record.gross_amount ?? '—' }}</span>
            <span v-else-if="column.key === 'tax'">{{ record.tax_amount ?? '—' }}</span>
            <span v-else-if="column.key === 'net'">{{ record.net_amount ?? '—' }}</span>
            <template v-else-if="column.key === 'paid'">
              <strong v-if="record.paid_amount != null">{{ record.paid_amount }}</strong>
              <div class="muted">{{ paymentNames[record.payment_status_code] ?? '暂无回执' }}</div>
            </template>
          </template>
        </a-table>
      </section>
    </template>
    <template #footer><a-button @click="open = false">关闭</a-button></template>
  </a-modal>
  <PayrollSlipDialog :payroll-id="slipPayrollId" @close="slipPayrollId = undefined" />
</template>

<style scoped>
.month-payroll-section { margin-top: 20px; min-width: 0; }
.month-payroll-section h3 { margin: 0 0 8px; }
.month-payroll-totals { overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; }
.month-payroll-totals table { width: 100%; min-width: 490px; border-collapse: collapse; }
.month-payroll-totals :is(th, td) { padding: 8px 10px; text-align: start; border-bottom: 1px solid var(--line); }
.month-payroll-totals td { font-variant-numeric: tabular-nums; }
.month-payroll-totals tbody tr:last-child :is(th, td) { border-bottom: 0; }
</style>
