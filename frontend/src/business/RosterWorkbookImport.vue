<script setup lang="ts">
/** 使用固定模板导入首次入职，工号由任用服务在提交时生成。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import type { CatalogDepartment, CatalogPosition } from './PositionCatalog.vue'
import './records.css'

interface RosterImportRow {
  line: number; source_line_key: string | null; status: 'READY' | 'REUSE' | 'ERROR'; messages: string[]
  full_name?: string; department_code?: string; position_code?: string; employment_type_code?: string; hired_on?: string
  employee_id?: number; employment_id?: number; employee_no?: string
}
interface RosterImportReport {
  ok: boolean; rows: RosterImportRow[]; preview_token: string | null; file_error: string | null; committed: boolean
}

const props = defineProps<{
  departments: CatalogDepartment[]; positions: CatalogPosition[]; employmentTypes: { value: string; label: string }[]
}>()
const emit = defineEmits<{ imported: [] }>()
const base = '/api/preview/roster/import/'
const maxWorkbookBytes = 512 * 1024
const sourcePattern = /^[A-Za-z0-9][A-Za-z0-9._:\/-]{0,127}$/
const rowStatus = { READY: '可提交', REUSE: '复用原入职', ERROR: '待修正' }
const open = ref(false)
const source = ref('')
const workbook = ref('')
const fileName = ref('')
const fileError = ref('')
const failure = ref('')
const report = ref<RosterImportReport>()
const reading = ref(false)
const busy = ref<'preflight' | 'commit'>()
let fileRead = 0
let draftVersion = 0
const sourceValid = computed(() => sourcePattern.test(source.value.trim()))
const ready = computed(() => sourceValid.value && !!workbook.value && !reading.value && !busy.value)
const canCommit = computed(() => ready.value && !!report.value?.ok && !!report.value.preview_token && !report.value.committed)

const departmentId = ref<number>()
const positionId = ref<number>()
const departmentOptions = computed(() => props.departments.map(item => ({ value: item.id, label: `${item.name} · ${item.code}` })))
const positionOptions = computed(() => props.positions.filter(item => item.department_id === departmentId.value)
  .map(item => ({ value: item.id, label: `${item.name} · ${item.code}` })))
const chosenDepartment = computed(() => props.departments.find(item => item.id === departmentId.value))
const chosenPosition = computed(() => props.positions.find(item => item.id === positionId.value && item.department_id === departmentId.value))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
watch(departmentId, () => { positionId.value = undefined })

function clearReport() {
  draftVersion += 1
  report.value = undefined
  failure.value = ''
}
watch(source, clearReport, { flush: 'sync' })

function close() {
  if (busy.value) return
  open.value = false
  fileRead += 1
  reading.value = false
  workbook.value = fileName.value = source.value = fileError.value = ''
  departmentId.value = positionId.value = undefined
  clearReport()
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
  const payload = { source_record_key: source.value.trim(), workbook_data: workbook.value,
    preview_token: stage === 'commit' ? report.value?.preview_token : undefined }
  clearReport()
  const token = draftVersion
  busy.value = stage
  try {
    const result = await request<RosterImportReport>(`${base}${stage}/`, 'POST', payload)
    if (token !== draftVersion || !open.value) return
    report.value = result
    if (result.committed) emit('imported')
  } catch (error) {
    if (token === draftVersion) failure.value = errorMessage(error)
  } finally { busy.value = undefined }
}
</script>

<template>
  <a-button @click="open = true">批量导入首次入职</a-button>
  <a-modal :open="open" title="批量导入首次入职" :width="840" wrap-class-name="business-dialog"
    :closable="!busy" :mask-closable="false" :keyboard="!busy" @cancel="close">
    <div class="business-actions">
      <a-button type="link" :href="base + 'template/'">下载花名册模板</a-button>
    </div>
    <p class="muted">填写模板的「首次入职」工作表。已有员工请使用转岗、转正、离职或再入职入口。</p>
    <p class="muted">先在「部门与岗位」维护目录。更新工作簿时沿用原台账编号和同一人员的来源行码。</p>
    <details class="roster-import-catalog">
      <summary>查找部门、岗位与用工类型编码</summary>
      <a-form layout="vertical" :colon="false">
        <div class="business-grid">
          <a-form-item label="部门编码查询" html-for="roster-import-dept">
            <a-select id="roster-import-dept" v-model:value="departmentId" aria-label="部门编码查询" :options="departmentOptions"
              show-search allow-clear option-filter-prop="label" :get-popup-container="popup" placeholder="选择部门" />
          </a-form-item>
          <a-form-item label="岗位编码查询" html-for="roster-import-position">
            <a-select id="roster-import-position" v-model:value="positionId" aria-label="岗位编码查询" :options="positionOptions"
              :disabled="!departmentId" show-search allow-clear option-filter-prop="label" :get-popup-container="popup"
              placeholder="选择部门下的岗位" not-found-content="该部门暂无有效岗位" />
          </a-form-item>
        </div>
      </a-form>
      <p v-if="chosenDepartment || chosenPosition" class="muted">
        <template v-if="chosenDepartment">部门编码 <code>{{ chosenDepartment.code }}</code></template>
        <template v-if="chosenPosition"> · 岗位编码 <code>{{ chosenPosition.code }}</code></template>
      </p>
      <p class="muted">用工类型
        <span v-for="kind in employmentTypes" :key="kind.value" class="roster-import-type">{{ kind.label }} <code>{{ kind.value }}</code></span>
      </p>
    </details>
    <a-form layout="vertical" :colon="false" :disabled="!!busy">
      <a-form-item label="来源台账编号" html-for="roster-import-source" required
        :validate-status="source.trim() && !sourceValid ? 'error' : undefined"
        :help="source.trim() && !sourceValid ? '请用字母或数字开头，可用 . _ : / -。' : undefined"
        extra="填写长期使用的台账标识。来源行码以文本写入模板第一列，每名新员工一条，前导零保留。">
        <a-input id="roster-import-source" v-model:value="source" :maxlength="128" autocomplete="off" />
      </a-form-item>
      <a-form-item label="选择花名册 XLSX" html-for="roster-import-file" required>
        <input id="roster-import-file" type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          aria-describedby="roster-import-file-help" :aria-invalid="!!fileError" :disabled="!!busy" @change="chooseFile" />
        <div id="roster-import-file-help" class="muted">最多 512 KiB、200 条。入职日期填写 Excel 日期或 YYYY-MM-DD。</div>
        <div class="muted roster-import-name" role="status">{{ reading ? '正在读取…' : fileName ? `已读取 ${fileName}` : '' }}</div>
        <a-alert v-if="fileError" type="error" class="business-alert" show-icon role="alert" :message="fileError" />
      </a-form-item>
    </a-form>
    <a-alert v-if="failure || report?.file_error" type="error" class="business-alert" show-icon role="alert"
      :message="failure || report?.file_error" />
    <template v-if="report?.rows.length">
      <a-alert v-if="report.committed" class="business-alert" type="success" show-icon role="status"
        :message="`已处理 ${report.rows.length} 条首次入职记录。`" />
      <a-alert v-else-if="report.ok" class="business-alert" type="info" show-icon role="status"
        :message="`预检通过，共 ${report.rows.length} 条。`" />
      <a-alert v-else class="business-alert" type="warning" show-icon message="请按工作表行修正后重新预检。" />
      <div class="roster-import-table" role="region" aria-label="花名册逐行结果" tabindex="0">
        <table aria-label="首次入职逐行核对">
          <thead><tr><th scope="col">工作表行</th><th scope="col">来源行码</th><th scope="col">员工</th><th scope="col">部门与岗位</th>
            <th scope="col">入职日期</th><th scope="col">实际工号</th><th scope="col">状态及说明</th></tr></thead>
          <tbody><tr v-for="row in report.rows" :key="row.line">
            <td>{{ row.line }}</td><td translate="no">{{ row.source_line_key ?? '—' }}</td>
            <td>{{ row.full_name ?? '—' }}<div v-if="row.employment_type_code" class="muted">{{ row.employment_type_code }}</div></td>
            <td>{{ row.department_code ?? '—' }}<div v-if="row.position_code" class="muted">{{ row.position_code }}</div></td>
            <td class="roster-import-date">{{ row.hired_on ?? '—' }}</td>
            <td translate="no">{{ row.employee_no ?? (row.status === 'READY' ? '提交后分配' : '—') }}</td>
            <td>{{ report.committed && row.status === 'READY' ? '已登记入职' : rowStatus[row.status] }}
              <div v-if="row.messages.length" class="muted">{{ row.messages.join(' · ') }}</div>
            </td>
          </tr></tbody>
        </table>
      </div>
    </template>
    <template #footer>
      <a-button :disabled="!!busy" @click="close">关闭</a-button>
      <a-button :loading="busy === 'preflight'" :disabled="!ready" @click="submit('preflight')">预检花名册</a-button>
      <a-button type="primary" :loading="busy === 'commit'" :disabled="!canCommit" @click="submit('commit')">提交首次入职</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.roster-import-catalog { margin: 0 0 12px; padding: 8px 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.roster-import-catalog .business-grid { margin-top: 8px; }
.roster-import-catalog p { margin: 4px 0; }
.roster-import-type { display: inline-block; margin-inline-start: 8px; }
.roster-import-name, .roster-import-catalog { overflow-wrap: anywhere; }
#roster-import-file { display: block; max-width: 100%; }
#roster-import-file:focus-visible, .roster-import-table:focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
.roster-import-table { max-height: 280px; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: 8px; }
.roster-import-table table { width: 100%; min-width: 720px; border-collapse: collapse; }
.roster-import-table :is(th, td) { padding: 8px; border-bottom: 1px solid var(--line); text-align: start; overflow-wrap: anywhere; }
.roster-import-table thead th { background: var(--canvas); }
.roster-import-date { white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>
