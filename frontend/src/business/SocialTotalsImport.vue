<script setup lang="ts">
/** 以原始账单的归属月和版本逐行预检、提交社保合计。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface EmployeeChoice { id: number; name: string; employee_nos?: string[] }
interface SocialBill { id: number; revision_no: number; status_code: string; is_latest: boolean; source_record_key: string }
interface SocialImportRow {
  line: number; employee_id: number | null; source_line_key: string | null
  status: 'READY' | 'REUSE' | 'ERROR'; messages: string[]; status_code?: string
  personal_amount?: string | null; employer_amount?: string | null; social_input_id?: number
}
interface SocialImportReport {
  ok: boolean; rows: SocialImportRow[]; preview_token: string | null; file_error: string | null; committed: boolean
}

const props = defineProps<{ month: string; employees: EmployeeChoice[]; disabled?: boolean }>()
const emit = defineEmits<{
  imported: [periodMonth: string, employees: { id: number; name?: string }[]]
  review: [selection: { periodMonth: string; employeeId: number }]
}>()
const base = '/api/preview/payroll-inputs/social-import/'
const maxCsvBytes = 48 * 1024
const maxRequestBytes = 100 * 1024
const rowStatuses = { READY: '可提交', REUSE: '复用原版本', ERROR: '待修正' }
const recordStatuses: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废' }
const open = ref(false)
const period = ref('')
const csv = ref('')
const fileName = ref('')
const sourceKey = ref('')
const sourceVersion = ref('')
const reference = ref('')
const fileError = ref('')
const failure = ref('')
const report = ref<SocialImportReport>()
const reading = ref(false)
const busy = ref<'preflight' | 'commit'>()
let fileRead = 0
let draftVersion = 0
const ready = computed(() => !!period.value && !!csv.value && !!sourceKey.value.trim() && !!sourceVersion.value.trim() &&
  !!reference.value.trim() && !reading.value && !busy.value)
const canCommit = computed(() => ready.value && !!report.value?.ok && !!report.value.preview_token && !report.value.committed)

const search = ref('')
const searchedEmployees = ref<EmployeeChoice[]>([])
const selected = ref<EmployeeChoice>()
const searchLoading = ref(false)
const searchError = ref('')
const moreEmployees = ref(false)
const currentBill = ref<SocialBill>()
const billLoading = ref(false)
const billChecked = ref(false)
const billError = ref('')
let billRead = 0
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const employeesById = computed(() => new Map(
  [...props.employees, ...(selected.value ? [selected.value] : []), ...searchedEmployees.value].map(employee => [employee.id, employee]),
))
const employeeOptions = computed(() => {
  const term = search.value.trim().toLocaleLowerCase()
  const visible = new Map<number, EmployeeChoice>()
  for (const item of props.employees) {
    if (!term || item.name.toLocaleLowerCase().includes(term) || String(item.id) === term) visible.set(item.id, item)
  }
  for (const item of searchedEmployees.value) visible.set(item.id, item)
  if (selected.value && !visible.has(selected.value.id)) visible.set(selected.value.id, selected.value)
  return [...visible.values()].map(item => ({ value: item.id, label: `${item.name} · 员工编号 ${item.id}` +
    (item.employee_nos?.length ? ` · ${item.employee_nos.join(' / ')}` : '') }))
})

function clearReport() {
  draftVersion += 1
  report.value = undefined
  failure.value = ''
}

function start() {
  period.value = props.month
  open.value = true
}

function close() {
  if (busy.value) return
  open.value = false
  fileRead += 1
  reading.value = false
  fileName.value = csv.value = sourceKey.value = sourceVersion.value = reference.value = fileError.value = ''
  search.value = ''
  selected.value = undefined
  clearReport()
}

watch([period, sourceKey, sourceVersion, reference], clearReport, { flush: 'sync' })
watch([open, search, period], ([visible, query, month], _, onCleanup) => {
  searchedEmployees.value = []
  searchLoading.value = false
  searchError.value = ''
  moreEmployees.value = false
  const term = query.trim().slice(0, 128)
  if (!visible || !month || !term) return
  searchLoading.value = true
  let current = true
  // 本地员工可立即按姓名或编号查找，工号和更多当月员工沿用工资查询。
  const timer = setTimeout(async () => {
    const params = new URLSearchParams({ period_month: month + '-01', q: term })
    try {
      const result = await request<{ items: EmployeeChoice[]; has_more: boolean }>(`/api/preview/payroll/employee-month/options/?${params}`)
      if (current) { searchedEmployees.value = result.items; moreEmployees.value = result.has_more }
    } catch (error) {
      if (current) searchError.value = errorMessage(error)
    } finally {
      if (current) searchLoading.value = false
    }
  }, 250)
  onCleanup(() => { current = false; clearTimeout(timer) })
})

watch([() => selected.value?.id, period, open], () => {
  billRead += 1
  currentBill.value = undefined
  billLoading.value = false
  billChecked.value = false
  billError.value = ''
})

function chooseEmployee(value: unknown) {
  selected.value = typeof value === 'number' ? employeesById.value.get(value) : undefined
  search.value = ''
}

async function lookupBill() {
  if (!period.value || !selected.value || billLoading.value) return
  const token = ++billRead
  const query = new URLSearchParams({ period_month: period.value + '-01', employee_id: String(selected.value.id) })
  billLoading.value = true
  billError.value = ''
  try {
    const result = await request<{ social: SocialBill[] }>(`/api/preview/payroll-inputs/?${query}`)
    if (token === billRead) {
      currentBill.value = result.social.find(row => row.is_latest && row.status_code !== 'VOID')
      billChecked.value = true
    }
  } catch (error) {
    if (token === billRead) billError.value = errorMessage(error)
  } finally { if (token === billRead) billLoading.value = false }
}

async function chooseFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  const token = ++fileRead
  input.value = ''
  clearReport()
  csv.value = fileName.value = fileError.value = ''
  reading.value = false
  if (!file) return
  if (!file.name.toLowerCase().endsWith('.csv') || !file.size || file.size > maxCsvBytes) {
    fileError.value = '请选择不超过 48 KiB 的 UTF-8 CSV。'
    return
  }
  reading.value = true
  try {
    const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    if (token === fileRead) {
      if (!content.trim()) { fileError.value = 'CSV 没有可读取的内容。'; return }
      csv.value = content
      fileName.value = file.name
    }
  } catch {
    if (token === fileRead) fileError.value = '请将文件保存为 UTF-8 CSV 后重试。'
  } finally { if (token === fileRead) reading.value = false }
}

async function submit(stage: 'preflight' | 'commit') {
  if (!ready.value || (stage === 'commit' && !canCommit.value)) return
  const data = {
    period_month: period.value + '-01', source_record_key: sourceKey.value.trim(), source_version_key: sourceVersion.value.trim(),
    source_reference: reference.value.trim(), csv_text: csv.value,
    preview_token: stage === 'commit' ? report.value?.preview_token : undefined,
  }
  clearReport()
  if (new TextEncoder().encode(JSON.stringify(data)).length > maxRequestBytes) {
    failure.value = '本批数据超过提交大小，请拆分 CSV。'
    return
  }
  const token = draftVersion
  busy.value = stage
  try {
    const response = await request<SocialImportReport>(`${base}${stage}/`, 'POST', data)
    if (token !== draftVersion || !open.value) return
    report.value = response
    if (response.committed) {
      billRead += 1
      currentBill.value = undefined
      billLoading.value = billChecked.value = false
      billError.value = ''
      const employees = response.rows.flatMap(row => row.employee_id && row.social_input_id
        ? [{ id: row.employee_id, name: employeesById.value.get(row.employee_id)?.name }] : [])
      emit('imported', data.period_month, employees)
    }
  } catch (error) {
    if (token === draftVersion) failure.value = errorMessage(error)
  } finally { busy.value = undefined }
}

function reviewEmployee(id: number) {
  emit('review', { periodMonth: period.value + '-01', employeeId: id })
  close()
}
</script>

<template>
  <a-button :disabled="disabled" @click="start">批量导入社保合计</a-button>
  <a-modal :open="open" title="批量导入社保合计" :width="820" wrap-class-name="business-dialog"
    :closable="!busy" :mask-closable="false" :keyboard="!busy" @cancel="close">
    <div class="business-actions">
      <a-button type="link" :href="base + 'template/'">下载社保合计模板</a-button>
    </div>
    <p class="muted">按员工登记账单合计。缺失的金额留空，确认的零填 0。提交后在社保账单逐条确认。</p>
    <a-form layout="vertical" :colon="false" :disabled="!!busy">
      <div class="business-grid">
        <a-form-item label="社保归属月" html-for="social-import-period" required>
          <a-input id="social-import-period" v-model:value="period" type="month" />
        </a-form-item>
        <a-form-item label="查找员工编号" html-for="social-import-employee">
          <a-select id="social-import-employee" :value="selected?.id" aria-label="查找员工编号" show-search allow-clear
            :options="employeeOptions" :filter-option="false" :loading="searchLoading" :get-popup-container="popup"
            placeholder="输入姓名、员工编号或任用工号" @search="search = $event" @update:value="chooseEmployee" />
        </a-form-item>
      </div>
      <p v-if="moreEmployees" class="muted">请输入更完整的姓名、员工编号或工号缩小范围。</p>
      <a-alert v-if="searchError" class="business-alert" type="warning" show-icon :message="searchError" />
      <div v-if="selected" class="social-import-lookup">
        <div class="business-actions">
          <strong>员工编号 {{ selected.id }}</strong><span class="muted" translate="no">CSV employee_id</span>
          <a-button class="query-action" size="small" :loading="billLoading" :disabled="!period || !!busy" @click="lookupBill">查询本月更正记录</a-button>
        </div>
        <a-alert v-if="billError" class="business-alert" type="warning" show-icon :message="billError" />
        <p v-else-if="currentBill" class="muted" role="status">
          当前社保记录 #{{ currentBill.id }} · V{{ currentBill.revision_no }} · {{ recordStatuses[currentBill.status_code] ?? currentBill.status_code }} · {{ currentBill.source_record_key }}
        </p>
        <p v-else-if="billChecked" class="muted" role="status">该员工在所选月份暂无可更正的社保记录。</p>
      </div>
      <details class="social-import-help">
        <summary>社保更正填写说明</summary>
        <p class="muted">将所选员工当月的当前社保记录编号填入 <code>supersedes_social_input_id</code>，填写 <code>correction_reason</code> 并使用新的账单来源版本。</p>
      </details>
      <a-form-item label="选择社保 CSV" html-for="social-import-file" required>
        <input id="social-import-file" type="file" accept=".csv,text/csv" aria-describedby="social-import-file-help"
          :aria-invalid="!!fileError" :disabled="!!busy" @change="chooseFile" />
        <div id="social-import-file-help" class="muted">UTF-8 CSV，最多 48 KiB、200 条。每行填写稳定的来源行标识。</div>
        <div class="muted social-import-name" role="status">{{ reading ? '正在读取…' : fileName ? `已读取 ${fileName}` : '' }}</div>
        <a-alert v-if="fileError" class="business-alert" type="error" show-icon role="alert" :message="fileError" />
      </a-form-item>
      <div class="business-grid">
        <a-form-item label="来源记录编号" html-for="social-import-source" required>
          <a-input id="social-import-source" v-model:value="sourceKey" :maxlength="128" autocomplete="off" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="social-import-version" required>
          <a-input id="social-import-version" v-model:value="sourceVersion" :maxlength="64" autocomplete="off" />
        </a-form-item>
      </div>
      <a-form-item label="来源说明" html-for="social-import-reference" required>
        <a-input id="social-import-reference" v-model:value="reference" :maxlength="255" placeholder="填写实际账单名称或依据" />
      </a-form-item>
    </a-form>
    <a-alert v-if="failure || report?.file_error" class="business-alert" type="error" show-icon role="alert"
      :message="failure || report?.file_error" />
    <template v-if="report?.rows.length">
      <a-alert v-if="report.committed" class="business-alert" type="success" show-icon role="status"
        :message="`已处理 ${report.rows.length} 条社保合计。请按员工逐条核对并确认。`" />
      <a-alert v-else-if="report.ok" class="business-alert" type="info" show-icon role="status"
        :message="`预检通过，共 ${report.rows.length} 条。`" />
      <a-alert v-else class="business-alert" type="warning" show-icon message="请按文件行修正后重新预检。" />
      <div class="social-import-table" role="region" aria-label="社保逐行结果" tabindex="0">
        <table aria-label="社保合计核对">
          <thead><tr><th scope="col">文件行</th><th scope="col">员工编号</th><th scope="col">来源行</th>
            <th scope="col">个人缴费（元）</th><th scope="col">单位缴费（元）</th><th scope="col">状态及说明</th></tr></thead>
          <tbody><tr v-for="row in report.rows" :key="row.line">
            <td>{{ row.line }}</td>
            <td>{{ row.employee_id ?? '—' }}<div v-if="row.employee_id && employeesById.get(row.employee_id)" class="muted">{{ employeesById.get(row.employee_id)?.name }}</div></td>
            <td translate="no">{{ row.source_line_key ?? '—' }}</td>
            <td class="social-import-amount">{{ row.personal_amount ?? '待提供' }}</td>
            <td class="social-import-amount">{{ row.employer_amount ?? '待提供' }}</td>
            <td>
              {{ report.committed && row.status === 'READY' ? '已登记' : rowStatuses[row.status] }}
              <span v-if="row.status_code"> · {{ recordStatuses[row.status_code] ?? row.status_code }}</span>
              <span v-if="row.social_input_id"> · 社保 #{{ row.social_input_id }}</span>
              <div v-if="row.messages.length" class="muted">{{ row.messages.join(' · ') }}</div>
              <a-button v-if="report.committed && row.social_input_id && row.employee_id" size="small" type="link"
                @click="reviewEmployee(row.employee_id)">查看社保账单</a-button>
            </td>
          </tr></tbody>
        </table>
      </div>
    </template>
    <template #footer>
      <a-button :disabled="!!busy" @click="close">关闭</a-button>
      <a-button :loading="busy === 'preflight'" :disabled="!ready" @click="submit('preflight')">预检社保合计</a-button>
      <a-button type="primary" :loading="busy === 'commit'" :disabled="!canCommit" @click="submit('commit')">提交社保合计</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.social-import-name, .social-import-lookup, .social-import-help { overflow-wrap: anywhere; }
.social-import-lookup, .social-import-help { margin-bottom: 12px; }
.social-import-lookup p { margin: 4px 0 0; }
.social-import-help p { margin: 4px 0 0; }
#social-import-file { display: block; max-width: 100%; }
#social-import-file:focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
.social-import-table { max-height: 280px; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: 8px; }
.social-import-table:focus-visible { outline: 3px solid var(--primary); }
.social-import-table table { width: 100%; min-width: 620px; border-collapse: collapse; }
.social-import-table :is(th, td) { padding: 8px; border-bottom: 1px solid var(--line); text-align: start; overflow-wrap: anywhere; }
.social-import-table thead th { background: var(--canvas); }
.social-import-table .social-import-amount { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>
