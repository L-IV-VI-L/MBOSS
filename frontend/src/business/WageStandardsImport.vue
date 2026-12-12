<script setup lang="ts">
/** 按历史任用工号预检工资标准明细，提交后仍由人事逐条确认标准版本。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface EmployeeChoice { id: number; name: string; employee_nos?: string[] }
interface StandardReference {
  id: number; version_no: number; employee_no: string | null; effective_from: string | null; effective_to: string | null
  source_record_key: string; status_code: string
}
interface WageImportRow {
  line: number; standard_group_key: string | null; employee_no?: string; valid_from?: string; valid_to?: string | null
  item_code?: string; item_name?: string; amount?: string; attendance_policy_code?: string
  status: 'READY' | 'REUSE' | 'ERROR'; messages: string[]; employee_id?: number; employment_id?: number
  wage_standard_id?: number; version_no?: number; status_code?: string; confirmation_order?: number
}
interface WageImportReport {
  ok: boolean; rows: WageImportRow[]; preview_token: string | null; file_error: string | null; committed: boolean
}

const props = defineProps<{ month: string; employeeId?: number; employees: EmployeeChoice[]; disabled?: boolean }>()
const emit = defineEmits<{
  imported: [employees: { id: number; name?: string }[]]
  review: [selection: { periodMonth: string; employeeId: number }]
}>()
const base = '/api/preview/payroll-inputs/wage-import/'
const maxWorkbookBytes = 512 * 1024
const rowStatuses = { READY: '可提交', REUSE: '复用原标准', ERROR: '待修正' }
const recordStatuses: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废' }
const policyLabels: Record<string, string> = { PRORATE: '按出勤折算', NOT_PRORATE: '不随出勤折算', UNRESOLVED: '待确认' }
const open = ref(false)
const workbook = ref('')
const fileName = ref('')
const sourceKey = ref('')
const sourceVersion = ref('')
const reference = ref('')
const fileError = ref('')
const failure = ref('')
const report = ref<WageImportReport>()
const reading = ref(false)
const busy = ref<'preflight' | 'commit'>()
let draftVersion = 0
let fileRead = 0
const ready = computed(() => !!workbook.value && !!sourceKey.value.trim() && !!sourceVersion.value.trim() && !reading.value && !busy.value)
const canCommit = computed(() => ready.value && !!report.value?.ok && !!report.value.preview_token && !report.value.committed)
const reviewLines = computed(() => {
  const seenStandards = new Set<number>()
  const lines = new Set<number>()
  for (const row of report.value?.rows ?? []) {
    if (!row.wage_standard_id || seenStandards.has(row.wage_standard_id) || !row.employee_id || !row.valid_from) continue
    seenStandards.add(row.wage_standard_id)
    lines.add(row.line)
  }
  return lines
})

const lookupMonth = ref('')
const lookupEmployee = ref<EmployeeChoice>()
const lookupQuery = ref('')
const remoteEmployees = ref<EmployeeChoice[]>([])
const employeeLoading = ref(false)
const employeeError = ref('')
const hasMoreEmployees = ref(false)
const lookupResults = ref<StandardReference[]>()
const lookupLoading = ref(false)
const lookupError = ref('')
let lookupRead = 0
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const employeeById = computed(() => new Map(
  [...props.employees, ...(lookupEmployee.value ? [lookupEmployee.value] : []), ...remoteEmployees.value].map(item => [item.id, item]),
))
const employeeOptions = computed(() => {
  const term = lookupQuery.value.trim().toLocaleLowerCase()
  const options = new Map<number, EmployeeChoice>()
  for (const item of props.employees) {
    if (!term || item.name.toLocaleLowerCase().includes(term) || String(item.id) === term) options.set(item.id, item)
  }
  for (const item of remoteEmployees.value) options.set(item.id, item)
  if (lookupEmployee.value && !options.has(lookupEmployee.value.id)) options.set(lookupEmployee.value.id, lookupEmployee.value)
  return [...options.values()].map(item => ({ value: item.id, label: `${item.name} · ${item.employee_nos?.join(' / ') || `员工编号 ${item.id}`}` }))
})

function clearReport() {
  draftVersion += 1
  report.value = undefined
  failure.value = ''
}

function start() {
  lookupMonth.value = props.month
  lookupEmployee.value = props.employees.find(item => item.id === props.employeeId)
  open.value = true
}

function close() {
  if (busy.value) return
  open.value = false
  fileRead += 1
  reading.value = false
  workbook.value = fileName.value = sourceKey.value = sourceVersion.value = reference.value = fileError.value = ''
  lookupEmployee.value = undefined
  lookupQuery.value = ''
  clearReport()
}

watch([sourceKey, sourceVersion, reference], clearReport, { flush: 'sync' })
watch([open, lookupMonth, lookupQuery], ([visible, month, rawQuery], _, onCleanup) => {
  remoteEmployees.value = []
  employeeLoading.value = false
  employeeError.value = ''
  hasMoreEmployees.value = false
  const term = rawQuery.trim().slice(0, 128)
  if (!visible || !month || !term) return
  employeeLoading.value = true
  let current = true
  const timer = setTimeout(async () => {
    const params = new URLSearchParams({ period_month: month + '-01', q: term })
    try {
      const result = await request<{ items: EmployeeChoice[]; has_more: boolean }>(`/api/preview/payroll/employee-month/options/?${params}`)
      if (current) { remoteEmployees.value = result.items; hasMoreEmployees.value = result.has_more }
    } catch (error) {
      if (current) employeeError.value = errorMessage(error)
    } finally { if (current) employeeLoading.value = false }
  }, 250)
  onCleanup(() => { current = false; clearTimeout(timer) })
})

watch([open, lookupMonth, () => lookupEmployee.value?.id], () => {
  lookupRead += 1
  lookupResults.value = undefined
  lookupLoading.value = false
  lookupError.value = ''
})

function chooseEmployee(value: unknown) {
  lookupEmployee.value = typeof value === 'number' ? employeeById.value.get(value) : undefined
  lookupQuery.value = ''
}

async function findStandards() {
  if (!lookupMonth.value || !lookupEmployee.value || lookupLoading.value) return
  const token = ++lookupRead
  const selectedMonth = lookupMonth.value
  const firstDay = selectedMonth + '-01'
  const params = new URLSearchParams({ period_month: firstDay, employee_id: String(lookupEmployee.value.id) })
  lookupResults.value = undefined
  lookupError.value = ''
  lookupLoading.value = true
  try {
    const result = await request<{ standards: StandardReference[] }>(`/api/preview/payroll-inputs/?${params}`)
    if (token === lookupRead) {
      lookupResults.value = result.standards.filter(row => row.status_code === 'CONFIRMED' && row.effective_from &&
        row.effective_from.slice(0, 7) <= selectedMonth && (!row.effective_to || row.effective_to > firstDay))
    }
  } catch (error) {
    if (token === lookupRead) lookupError.value = errorMessage(error)
  } finally { if (token === lookupRead) lookupLoading.value = false }
}

function readWorkbook(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const value = reader.result
      const separator = typeof value === 'string' ? value.indexOf(',') : -1
      if (typeof value !== 'string' || separator < 0) reject(new Error('无法读取工作簿。'))
      else resolve(value.slice(separator + 1))
    }
    reader.onerror = reader.onabort = () => reject(new Error('无法读取工作簿。'))
    reader.readAsDataURL(file)
  })
}

async function chooseFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  const token = ++fileRead
  clearReport()
  workbook.value = fileName.value = fileError.value = ''
  reading.value = false
  if (!file) return
  if (!file.name.toLowerCase().endsWith('.xlsx') || !file.size || file.size > maxWorkbookBytes) {
    fileError.value = '请选择不超过 512 KiB 的 XLSX 工作簿。'
    return
  }
  reading.value = true
  try {
    const value = await readWorkbook(file)
    if (token === fileRead) { workbook.value = value; fileName.value = file.name }
  } catch {
    if (token === fileRead) fileError.value = '无法读取工作簿，请重新选择文件。'
  } finally { if (token === fileRead) reading.value = false }
}

async function submit(stage: 'preflight' | 'commit') {
  if (!ready.value || (stage === 'commit' && !canCommit.value)) return
  const payload = {
    source_record_key: sourceKey.value.trim(), source_version_key: sourceVersion.value.trim(), source_reference: reference.value.trim() || undefined,
    workbook_data: workbook.value, preview_token: stage === 'commit' ? report.value?.preview_token : undefined,
  }
  clearReport()
  const token = draftVersion
  busy.value = stage
  try {
    const result = await request<WageImportReport>(`${base}${stage}/`, 'POST', payload)
    if (token !== draftVersion || !open.value) return
    report.value = result
    if (result.committed) {
      const employees = result.rows.flatMap(row => row.employee_id && row.wage_standard_id
        ? [{ id: row.employee_id, name: employeeById.value.get(row.employee_id)?.name }] : [])
      emit('imported', employees)
    }
  } catch (error) {
    if (token === draftVersion) failure.value = errorMessage(error)
  } finally { busy.value = undefined }
}

function reviewStandard(row: WageImportRow) {
  if (!row.employee_id || !row.valid_from) return
  emit('review', { employeeId: row.employee_id, periodMonth: row.valid_from.slice(0, 7) + '-01' })
  close()
}
</script>

<template>
  <a-button :disabled="disabled" @click="start">批量导入工资标准</a-button>
  <a-modal :open="open" title="批量导入工资标准" :width="900" wrap-class-name="business-dialog"
    :closable="!busy" :mask-closable="false" :keyboard="!busy" @cancel="close">
    <div class="business-actions"><a-button type="link" :href="base + 'template/'">下载工资标准模板</a-button></div>
    <p class="muted">填写「工资标准」工作表。同组各行填写一致的任用工号、生效日期和更正依据，组键与工号以文本录入。</p>
    <p class="muted">生效截止日为排他上限，留空表示持续。每个项目明确填写出勤折算方式。</p>
    <details class="wage-import-lookup">
      <summary>查找前版工资标准</summary>
      <p class="muted">按业务月和员工查找已确认的有效标准。更正时填写相应的前版记录编号和更正原因，并使用新的来源版本。</p>
      <a-form layout="vertical" :colon="false">
        <div class="business-grid">
          <a-form-item label="查询归属月" html-for="wage-import-lookup-month">
            <a-input id="wage-import-lookup-month" v-model:value="lookupMonth" type="month" />
          </a-form-item>
          <a-form-item label="查询员工或历史工号" html-for="wage-import-lookup-employee">
            <a-select id="wage-import-lookup-employee" :value="lookupEmployee?.id" aria-label="查询员工或历史工号"
              show-search allow-clear :filter-option="false" :loading="employeeLoading" :options="employeeOptions" :get-popup-container="popup"
              placeholder="输入姓名或历史任用工号" @search="lookupQuery = $event" @update:value="chooseEmployee" />
          </a-form-item>
        </div>
        <a-button class="query-action" :loading="lookupLoading" :disabled="!lookupMonth || !lookupEmployee" @click="findStandards">查询工资标准编号</a-button>
      </a-form>
      <p v-if="hasMoreEmployees" class="muted">请输入更完整的姓名或历史工号缩小范围。</p>
      <a-alert v-if="employeeError || lookupError" class="business-alert" type="warning" show-icon :message="employeeError || lookupError" />
      <p v-if="lookupResults && !lookupResults.length" class="muted" role="status">所选员工在此月暂无有效的已确认工资标准。</p>
      <ul v-if="lookupResults?.length" class="business-list" aria-label="可核对的工资标准编号">
        <li v-for="standard in lookupResults" :key="standard.id">
          <strong>工资标准 #{{ standard.id }} · V{{ standard.version_no }}</strong>
          <div class="muted">{{ standard.employee_no ?? '员工通用' }} · {{ standard.effective_from }} 至 {{ standard.effective_to ?? '持续' }}
            <span v-if="standard.effective_to">（不含）</span> · {{ standard.source_record_key }}</div>
        </li>
      </ul>
    </details>
    <a-form layout="vertical" :colon="false" :disabled="!!busy">
      <a-form-item label="选择工资标准 XLSX" html-for="wage-import-file" required>
        <input id="wage-import-file" type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          aria-describedby="wage-import-file-help" :aria-invalid="!!fileError" :disabled="!!busy" @change="chooseFile" />
        <div id="wage-import-file-help" class="muted">最多 512 KiB、200 条工资明细。</div>
        <div class="muted wage-import-name" role="status">{{ reading ? '正在读取…' : fileName ? `已读取 ${fileName}` : '' }}</div>
        <a-alert v-if="fileError" class="business-alert" type="error" show-icon role="alert" :message="fileError" />
      </a-form-item>
      <div class="business-grid">
        <a-form-item label="来源记录编号" html-for="wage-import-source" required>
          <a-input id="wage-import-source" v-model:value="sourceKey" :maxlength="128" autocomplete="off" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="wage-import-version" required>
          <a-input id="wage-import-version" v-model:value="sourceVersion" :maxlength="64" autocomplete="off" />
        </a-form-item>
      </div>
      <a-form-item label="来源说明" html-for="wage-import-reference">
        <a-input id="wage-import-reference" v-model:value="reference" :maxlength="255" />
      </a-form-item>
    </a-form>
    <a-alert v-if="failure || report?.file_error" class="business-alert" type="error" show-icon role="alert" :message="failure || report?.file_error" />
    <template v-if="report?.rows.length">
      <a-alert v-if="report.committed" class="business-alert" type="success" show-icon role="status"
        :message="`已处理 ${report.rows.length} 条工资明细。请按报告建议顺序逐条确认同一员工的标准版本。`" />
      <a-alert v-else-if="report.ok" class="business-alert" type="info" show-icon role="status" :message="`预检通过，共 ${report.rows.length} 条。`" />
      <a-alert v-else class="business-alert" type="warning" show-icon message="请按工作表行修正后重新预检。" />
      <div class="wage-import-table" role="region" aria-label="工资标准逐行结果" tabindex="0">
        <table aria-label="工资标准导入核对">
          <thead><tr><th scope="col">工作表行</th><th scope="col">工资标准组</th><th scope="col">任用工号与生效期间</th>
            <th scope="col">工资项目</th><th scope="col">金额（元）</th><th scope="col">出勤折算声明</th><th scope="col">状态及说明</th></tr></thead>
          <tbody><tr v-for="row in report.rows" :key="row.line">
            <td>{{ row.line }}</td>
            <td translate="no">{{ row.standard_group_key ?? '—' }}</td>
            <td>
              {{ row.employee_no ?? '—' }}<div v-if="row.employment_id" class="muted">任用 #{{ row.employment_id }}</div>
              <div v-if="row.valid_from" class="muted">{{ row.valid_from }} 至 {{ row.valid_to ?? '持续' }}<template v-if="row.valid_to">（不含）</template></div>
            </td>
            <td>{{ row.item_name ?? '—' }}<div v-if="row.item_code" class="muted">{{ row.item_code }}</div></td>
            <td class="wage-import-amount">{{ row.amount ?? '—' }}</td>
            <td v-if="row.attendance_policy_code">
              {{ policyLabels[row.attendance_policy_code] ?? row.attendance_policy_code }}<div class="muted">{{ row.attendance_policy_code }}</div>
            </td>
            <td v-else>—</td>
            <td>
              {{ report.committed && row.status === 'READY' ? '已登记' : rowStatuses[row.status] }}
              <span v-if="row.status_code"> · {{ recordStatuses[row.status_code] ?? row.status_code }}</span>
              <div v-if="row.wage_standard_id">工资标准 #{{ row.wage_standard_id }} · V{{ row.version_no }}</div>
              <div v-if="row.confirmation_order" class="muted">同一员工建议确认顺序 {{ row.confirmation_order }}</div>
              <div v-if="row.messages.length" class="muted">{{ row.messages.join(' · ') }}</div>
              <a-button v-if="report.committed && reviewLines.has(row.line)" size="small" type="link"
                @click="reviewStandard(row)">查看工资标准</a-button>
            </td>
          </tr></tbody>
        </table>
      </div>
    </template>
    <template #footer>
      <a-button :disabled="!!busy" @click="close">关闭</a-button>
      <a-button :loading="busy === 'preflight'" :disabled="!ready" @click="submit('preflight')">预检工资标准</a-button>
      <a-button type="primary" :loading="busy === 'commit'" :disabled="!canCommit" @click="submit('commit')">提交工资标准</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.wage-import-lookup { margin: 0 0 12px; padding: 8px 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.wage-import-lookup p { margin: 4px 0 8px; }
.wage-import-lookup, .wage-import-name { overflow-wrap: anywhere; }
#wage-import-file { display: block; max-width: 100%; }
#wage-import-file:focus-visible, .wage-import-table:focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
.wage-import-table { max-height: 280px; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: 8px; }
.wage-import-table table { width: 100%; min-width: 760px; border-collapse: collapse; }
.wage-import-table :is(th, td) { padding: 8px; border-bottom: 1px solid var(--line); text-align: start; overflow-wrap: anywhere; }
.wage-import-table thead th { background: var(--canvas); }
.wage-import-table .wage-import-amount { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>
