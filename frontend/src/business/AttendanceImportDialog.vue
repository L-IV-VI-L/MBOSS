<script setup lang="ts">
/** 出勤 CSV 和工作簿的逐行预检与确认提交。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import CsvColumnMapping, { type CsvColumn, type CsvMapping, type CsvMappingField } from './CsvColumnMapping.vue'
import WorkbookImportSource, { type WorkbookMappingSource, type WorkbookSelection } from './WorkbookImportSource.vue'
import './records.css'

interface ResultRow {
  line: number; employee_no: string | null; status: 'READY' | 'REUSE' | 'ERROR';
  status_code?: string; record_id?: number; messages: string[]
  mapped_values?: { unit_code: string; required_units: string | null; credited_units: string | null; rest_units: string | null }
}
interface Report {
  ok: boolean; rows: ResultRow[]; preview_token: string | null; file_error: string | null; committed: boolean
}

const props = defineProps<{ periodMonth: string }>()
const emit = defineEmits<{ close: []; imported: [] }>()
const sourceKey = ref('')
const sourceVersion = ref('')
const sourceReference = ref('')
const filename = ref('')
const csvText = ref('')
const format = ref<'STANDARD' | 'MAPPED' | 'XLSX'>('STANDARD')
const workbook = ref<WorkbookSelection>()
const columns = ref<CsvColumn[]>([])
const mapping = ref<CsvMapping>({})
const loadingColumns = ref(false)
const columnsError = ref('')
const fileError = ref('')
const error = ref('')
const report = ref<Report>()
const loadingFile = ref(false)
const busy = ref<'preflight' | 'commit'>()
const formats = [
  { value: 'STANDARD', label: 'MBOSS 标准模板' },
  { value: 'MAPPED', label: '原表列映射' },
  { value: 'XLSX', label: 'Excel 工作簿（XLSX）' },
]
const fields: CsvMappingField[] = [
  { key: 'employee_no', label: '任用工号', required: true },
  { key: 'source_line_key', label: '来源行标识', required: true, hint: '可选用原表中每行唯一的工号或记录编号。' },
  { key: 'period_month', label: '归属月', hint: '未选择时采用当前归属月。' },
  { key: 'unit_code', label: '出勤单位', allowFixed: true, hint: '原表代码为 DAY、HOUR、SESSION 或 UNRESOLVED。' },
  { key: 'required_units', label: '应出勤' },
  { key: 'credited_units', label: '计薪出勤' },
  { key: 'rest_units', label: '休息量' },
]
const units = [
  { value: 'DAY', label: '天' }, { value: 'HOUR', label: '小时' },
  { value: 'SESSION', label: '场' }, { value: 'UNRESOLVED', label: '待确认' },
]
const mapped = computed(() => format.value !== 'STANDARD')
const xlsx = computed(() => format.value === 'XLSX')
const mappingReady = computed(() => columns.value.length > 0 && fields.every(field => {
  const entry = mapping.value[field.key]
  if (!entry) return !field.required
  return 'column' in entry || !!entry.value.trim()
}))
const ready = computed(() => !!(xlsx.value ? workbook.value : csvText.value) && !!sourceKey.value.trim() && !!sourceVersion.value.trim()
  && !loadingFile.value && !busy.value && (!mapped.value || mappingReady.value))
const importError = computed(() => (!xlsx.value && (fileError.value || columnsError.value)) || error.value || report.value?.file_error || '')
const statusNames: Record<string, string> = { DRAFT: '待确认', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废' }
let selection = 0
let columnRequest = 0

watch([sourceKey, sourceVersion, sourceReference, mapping, () => props.periodMonth], () => { report.value = undefined; error.value = '' })

watch([format, csvText], async () => {
  const current = ++columnRequest
  columns.value = []
  mapping.value = {}
  columnsError.value = ''
  loadingColumns.value = false
  if (!xlsx.value) workbook.value = undefined
  if (format.value !== 'MAPPED' || !csvText.value) return
  loadingColumns.value = true
  try {
    const payload = { csv_text: csvText.value }
    if (new TextEncoder().encode(JSON.stringify(payload)).length > 64 * 1024) {
      columnsError.value = '本批数据超过提交大小，请拆分 CSV。'
      return
    }
    const result = await request<{ columns: CsvColumn[] }>('/api/preview/attendance/import/columns/', 'POST', payload)
    if (current === columnRequest) columns.value = result.columns
  } catch (failure) {
    if (current === columnRequest) columnsError.value = errorMessage(failure)
  } finally {
    if (current === columnRequest) loadingColumns.value = false
  }
})

function selectWorkbook(source: WorkbookMappingSource | undefined) {
  workbook.value = source?.workbook
  columns.value = source?.columns ?? []
  mapping.value = {}
  report.value = undefined
}

async function selectFile(event: Event) {
  const current = ++selection
  const file = (event.target as HTMLInputElement).files?.[0]
  report.value = undefined
  csvText.value = ''
  filename.value = file?.name ?? ''
  error.value = ''
  fileError.value = ''
  loadingFile.value = false
  if (!file) return
  if (!file.name.toLowerCase().endsWith('.csv') || file.size === 0 || file.size > 48 * 1024) {
    fileError.value = '请选择不超过 48 KiB 的 UTF-8 CSV 文件。'
    return
  }
  loadingFile.value = true
  try {
    const raw = await file.arrayBuffer()
    if (current === selection) csvText.value = new TextDecoder('utf-8', { fatal: true }).decode(raw)
  } catch {
    if (current === selection) fileError.value = '读取失败，请将文件另存为 UTF-8 CSV 后重试。'
  } finally {
    if (current === selection) loadingFile.value = false
  }
}

async function submit(stage: 'preflight' | 'commit') {
  if (!ready.value || (stage === 'commit' && (!report.value?.preview_token || report.value.committed))) return
  error.value = ''
  const payload = {
    period_month: props.periodMonth,
    source_record_key: sourceKey.value.trim(),
    source_version_key: sourceVersion.value.trim(),
    source_reference: sourceReference.value.trim() || undefined,
    csv_text: xlsx.value ? undefined : csvText.value,
    workbook: xlsx.value ? workbook.value : undefined,
    column_mapping: mapped.value ? mapping.value : undefined,
    preview_token: stage === 'commit' ? report.value?.preview_token : undefined,
  }
  if (!xlsx.value && new TextEncoder().encode(JSON.stringify(payload)).length > 64 * 1024) {
    error.value = '本批数据超过提交大小，请拆分 CSV。'
    return
  }
  busy.value = stage
  try {
    const route = xlsx.value ? `workbook/${stage}` : stage
    report.value = await request<Report>(`/api/preview/attendance/import/${route}/`, 'POST', payload)
    if (report.value.committed) emit('imported')
  } catch (failure) {
    report.value = undefined
    error.value = errorMessage(failure)
  } finally {
    busy.value = undefined
  }
}

function close() {
  if (!busy.value) emit('close')
}

function rowStatus(row: ResultRow) {
  if (row.status === 'ERROR') return '待修正'
  if (row.status === 'REUSE') return '复用原版本'
  return statusNames[row.status_code ?? ''] ?? '可提交'
}
</script>

<template>
  <a-modal :open="true" title="批量导入出勤" :width="760" wrap-class-name="business-dialog"
    :mask-closable="false" :keyboard="!busy" @cancel="close">
    <div class="business-actions attendance-import-summary">
      <strong>归属月 {{ periodMonth.slice(0, 7) }}</strong>
      <a-button size="small" type="link" href="/api/preview/attendance/import/template/">下载标准模板</a-button>
    </div>
    <p class="muted">每批最多 200 条出勤。出勤量留空时保留为缺失。</p>
    <details v-if="!mapped" class="attendance-template-help">
      <summary>模板填写说明</summary>
      <dl>
        <dt><code>employee_no</code></dt><dd>花名册中的完整任用工号。</dd>
        <dt><code>period_month</code></dt><dd>月份首日，例如 {{ periodMonth }}。</dd>
        <dt><code>source_line_key</code></dt><dd>原台账行的稳定标识。同一来源版本中每行使用不同标识。</dd>
        <dt><code>unit_code</code></dt><dd>DAY（天）、HOUR（小时）、SESSION（场）或 UNRESOLVED（待确认）。</dd>
        <dt><code>required_units</code>、<code>credited_units</code>、<code>rest_units</code></dt>
        <dd>应出勤、计薪出勤、休息量。按已核对数值填写，最多三位小数。</dd>
      </dl>
    </details>
    <a-alert v-if="importError" class="business-alert" type="error" role="alert" show-icon :message="importError" />
    <a-form layout="vertical" :colon="false" :disabled="!!busy" @finish="submit('preflight')">
      <a-form-item label="文件格式" html-for="attendance-import-format" required>
        <a-select id="attendance-import-format" v-model:value="format" aria-label="文件格式" :options="formats" />
      </a-form-item>
      <WorkbookImportSource v-if="xlsx" id-prefix="attendance-workbook" :disabled="!!busy" @change="selectWorkbook" />
      <a-form-item v-else label="选择 CSV 文件" html-for="attendance-import-file" required>
        <input id="attendance-import-file" class="attendance-import-file" type="file" accept=".csv,text/csv"
          :disabled="!!busy" @change="selectFile">
        <span v-if="filename && csvText" class="muted">已读取 {{ filename }}</span>
      </a-form-item>
      <a-spin v-if="loadingColumns" aria-label="读取原表列名" />
      <CsvColumnMapping v-if="mapped && columns.length" id-prefix="attendance-map" :columns="columns" :fields="fields"
        v-model:mapping="mapping" :disabled="!!busy">
        <template #fixed="{ field, value, inputId, setValue }">
          <a-select :id="inputId" :aria-label="field.label" :value="value || undefined" :options="units"
            placeholder="选择本批统一单位" @update:value="(next: string) => setValue(next)" />
        </template>
      </CsvColumnMapping>
      <div class="business-grid">
        <a-form-item label="来源记录编号" html-for="attendance-import-key" required>
          <a-input id="attendance-import-key" v-model:value="sourceKey" :maxlength="128" placeholder="填写原始台账或导出单编号" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="attendance-import-version" required>
          <a-input id="attendance-import-version" v-model:value="sourceVersion" :maxlength="64" placeholder="填写原始数据的版本标识" />
        </a-form-item>
      </div>
      <a-form-item label="来源说明" html-for="attendance-import-reference">
        <a-input id="attendance-import-reference" v-model:value="sourceReference" :maxlength="255" />
      </a-form-item>
    </a-form>
    <template v-if="report && !report.file_error">
      <a-alert v-if="report.committed" class="business-alert" type="success" role="status" show-icon
        :message="'已处理 ' + report.rows.length + ' 条出勤，可在月度列表中复核确认。'" />
      <a-alert v-else-if="report.ok" class="business-alert" type="info" role="status" show-icon
        :message="'预检通过，共 ' + report.rows.length + ' 条。'" />
      <a-alert v-else class="business-alert" type="warning" role="status" show-icon
        message="请根据原文件行号修正后重新预检。" />
      <div class="attendance-import-table">
        <table>
          <caption class="attendance-import-caption">导入逐行结果</caption>
          <thead><tr>
            <th scope="col">文件行</th><th scope="col">任用工号</th><th scope="col">状态</th>
            <th v-if="mapped" scope="col">出勤量核对</th><th scope="col">说明</th>
          </tr></thead>
          <tbody>
            <tr v-for="row in report.rows" :key="row.line">
              <td>{{ row.line }}</td><td>{{ row.employee_no ?? '—' }}</td><td>{{ rowStatus(row) }}</td>
              <td v-if="mapped" class="attendance-import-quantities">
                <template v-if="row.mapped_values">
                  <strong>{{ units.find(unit => unit.value === row.mapped_values?.unit_code)?.label ?? row.mapped_values.unit_code }}</strong>
                  <span>应出勤 {{ row.mapped_values.required_units ?? '—' }}</span>
                  <span>计薪出勤 {{ row.mapped_values.credited_units ?? '—' }}</span>
                  <span>休息量 {{ row.mapped_values.rest_units ?? '—' }}</span>
                </template>
                <span v-else>—</span>
              </td>
              <td>{{ row.messages.join('；') || (row.record_id ? '版本记录 ' + row.record_id : '—') }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <template #footer>
      <a-button :disabled="!!busy" @click="close">关闭</a-button>
      <a-button :disabled="!ready" :loading="busy === 'preflight'" @click="submit('preflight')">预检</a-button>
      <a-button type="primary" :disabled="!ready || !report?.ok || report.committed" :loading="busy === 'commit'"
        @click="submit('commit')">提交导入</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.attendance-import-summary { margin-bottom: 8px; }
.attendance-template-help { margin-bottom: 12px; }
.attendance-template-help summary { cursor: pointer; color: var(--primary); }
.attendance-template-help dl { margin: 8px 0 0; }
.attendance-template-help dd { margin-bottom: 6px; color: var(--muted); }
.attendance-import-file { display: block; max-width: 100%; color: var(--ink); }
.attendance-import-table { max-height: 280px; overflow: auto; border: 1px solid var(--line); border-radius: 8px; }
.attendance-import-table table { width: 100%; border-collapse: collapse; }
.attendance-import-caption { text-align: start; padding: 8px 10px; color: var(--ink); }
.attendance-import-table th, .attendance-import-table td { text-align: start; padding: 6px 10px; border-top: 1px solid var(--line); }
.attendance-import-quantities { font-variant-numeric: tabular-nums; }
.attendance-import-quantities span { display: block; white-space: nowrap; }
</style>
