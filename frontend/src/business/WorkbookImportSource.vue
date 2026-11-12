<script lang="ts">
/** 读取工作簿的可选工作表及指定表头，供业务页面明确选列。 */
import type { CsvColumn } from './CsvColumnMapping.vue'

export interface WorkbookSelection { data: string; sheet: string; header_row: number }
export interface WorkbookMappingSource { workbook: WorkbookSelection; columns: CsvColumn[] }
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { errorMessage, request } from '../platform/api'

const props = defineProps<{ idPrefix: string; disabled?: boolean }>()
const emit = defineEmits<{ change: [source: WorkbookMappingSource | undefined] }>()

const base = '/api/preview/workbook-import/'
const maxBytes = 512 * 1024
const maxHeaderRow = 100
const filename = ref('')
const encoded = ref('')
const sheets = ref<{ name: string }[]>([])
const sheet = ref<string>()
const headerRow = ref('')
const reading = ref<'sheets' | 'columns'>()
const columnCount = ref(0)
const failure = ref('')
let generation = 0

const sheetOptions = computed(() => sheets.value.map(item => ({ value: item.name, label: item.name })))
const selectedHeader = computed(() => {
  const value = headerRow.value.trim()
  if (!/^\d+$/.test(value)) return undefined
  const row = Number(value)
  return row >= 1 && row <= maxHeaderRow ? row : undefined
})
const canReadColumns = computed(() => !!encoded.value && !!sheet.value && selectedHeader.value != null && !reading.value)
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function invalidateColumns() {
  generation += 1
  columnCount.value = 0
  failure.value = ''
  reading.value = undefined
  emit('change', undefined)
}

function selectSheet(value?: string) {
  if (props.disabled) return
  sheet.value = value
  invalidateColumns()
}

function selectHeader(value: string) {
  if (props.disabled) return
  headerRow.value = value
  invalidateColumns()
}

function readEncoded(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const value = reader.result
      const separator = typeof value === 'string' ? value.indexOf(',') : -1
      if (typeof value !== 'string' || separator < 0) reject(new Error('无法读取工作簿。'))
      else resolve(value.slice(separator + 1))
    }
    reader.onerror = () => reject(new Error('无法读取工作簿。'))
    reader.onabort = () => reject(new Error('工作簿读取已取消。'))
    reader.readAsDataURL(file)
  })
}

async function selectFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || props.disabled) return
  invalidateColumns()
  filename.value = ''
  encoded.value = ''
  sheets.value = []
  sheet.value = undefined
  headerRow.value = ''
  if (!file.name.toLowerCase().endsWith('.xlsx') || !file.size || file.size > maxBytes) {
    failure.value = `请选择不超过 ${maxBytes / 1024} KiB 的 XLSX 工作簿。`
    return
  }
  const token = generation
  reading.value = 'sheets'
  try {
    const data = await readEncoded(file)
    if (token !== generation) return
    const result = await request<{ sheets: { name: string }[]; file_error?: string | null }>(base + 'sheets/', 'POST', { data })
    if (token !== generation) return
    if (result.file_error || !result.sheets.length) {
      failure.value = result.file_error || '工作簿中没有可选的工作表。'
      return
    }
    encoded.value = data
    filename.value = file.name
    sheets.value = result.sheets
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally { if (token === generation) reading.value = undefined }
}

async function readColumns() {
  const header = selectedHeader.value
  if (props.disabled || !canReadColumns.value || !sheet.value || header == null) return
  const workbook = { data: encoded.value, sheet: sheet.value, header_row: header }
  invalidateColumns()
  const token = generation
  reading.value = 'columns'
  try {
    const result = await request<{ columns: CsvColumn[]; file_error?: string | null }>(base + 'columns/', 'POST', workbook)
    if (token !== generation) return
    const columns = result.columns.filter(item => item.label.trim())
    if (result.file_error || !columns.length) {
      failure.value = result.file_error || '所选行没有可映射的列名。'
      return
    }
    columnCount.value = columns.length
    emit('change', { workbook, columns })
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally { if (token === generation) reading.value = undefined }
}

onBeforeUnmount(() => { generation += 1 })
</script>

<template>
  <div class="workbook-import-source">
    <a-form-item label="选择 XLSX 工作簿" :html-for="`${idPrefix}-file`" :extra="`XLSX · 最大 ${maxBytes / 1024} KiB`" required>
      <input :id="`${idPrefix}-file`" type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        :disabled="disabled" @change="selectFile" />
      <span v-if="filename" class="muted workbook-name">{{ filename }}</span>
    </a-form-item>
    <p v-if="reading === 'sheets'" class="muted" role="status">正在读取工作表…</p>
    <a-alert v-if="failure" class="business-alert" type="error" role="alert" show-icon :message="failure" />
    <template v-if="sheets.length">
      <p class="muted">映射字段使用工作表中的值。公式请先转为值，带前导零的工号或编号请存为文本。</p>
      <div class="business-grid">
        <a-form-item label="工作表" :html-for="`${idPrefix}-sheet`" required>
          <a-select :id="`${idPrefix}-sheet`" aria-label="工作表" :options="sheetOptions" :value="sheet" :disabled="disabled"
            :get-popup-container="popup" placeholder="选择要导入的工作表" show-search option-filter-prop="label" @update:value="selectSheet" />
        </a-form-item>
        <a-form-item label="表头所在行" :html-for="`${idPrefix}-header`" :extra="`填工作表行号，范围 1–${maxHeaderRow}。`" required>
          <a-input :id="`${idPrefix}-header`" :value="headerRow" :disabled="disabled" type="number" :min="1" :max="maxHeaderRow" :step="1"
            inputmode="numeric" @update:value="selectHeader" />
        </a-form-item>
      </div>
      <div class="business-actions workbook-actions">
        <a-button :disabled="disabled || !canReadColumns" :loading="reading === 'columns'" @click="readColumns">读取工作表表头</a-button>
        <span v-if="columnCount" class="muted" role="status">已读取 {{ columnCount }} 个可映射列</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.workbook-import-source { min-width: 0; }
.workbook-import-source input[type='file'] { display: block; max-width: 100%; }
.workbook-name { display: block; margin-top: 4px; overflow-wrap: anywhere; }
.workbook-actions { margin-bottom: 12px; }
</style>
