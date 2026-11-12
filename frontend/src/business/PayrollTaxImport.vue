<script setup lang="ts">
/** 对选定批次版本预检并回填已确认税额。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface TaxRow {
  line: number; payroll_record_id: number | null; source_line_key: string | null
  status: 'READY' | 'REUSE' | 'ERROR'; messages: string[]; tax_amount?: string; tax_input_id?: number
}
interface TaxReport { ok: boolean; rows: TaxRow[]; preview_token: string | null; file_error: string | null; committed: boolean }

const props = defineProps<{ batchId: number; batchLabel: string; historical: boolean }>()
const emit = defineEmits<{ imported: [] }>()
const base = '/api/preview/payroll/tax-import/'
const maxCsvBytes = 48 * 1024
const maxRequestBytes = 2 * maxCsvBytes + 4096
const open = ref(false)
const fileName = ref('')
const csv = ref('')
const sourceKey = ref('')
const sourceVersion = ref('')
const reference = ref('')
const fileError = ref('')
const failure = ref('')
const report = ref<TaxReport>()
const reading = ref(false)
const busy = ref<'preflight' | 'commit'>()
let generation = 0
const ready = computed(() => !!csv.value && !!sourceKey.value.trim() && !!sourceVersion.value.trim() && !reading.value && !busy.value)
const canCommit = computed(() => ready.value && !!report.value?.ok && !!report.value.preview_token && !report.value.committed)
const rowLabels = { READY: '可提交', REUSE: '复用原版本', ERROR: '待修正' }

function clearReport() {
  report.value = undefined
  failure.value = ''
}

watch([sourceKey, sourceVersion, reference], clearReport)
watch([open, () => props.batchId], () => {
  generation += 1
  fileName.value = csv.value = sourceKey.value = sourceVersion.value = reference.value = fileError.value = ''
  reading.value = false
  clearReport()
})

async function chooseFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  const token = ++generation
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
    if (token === generation) { csv.value = content; fileName.value = file.name }
  } catch {
    if (token === generation) fileError.value = '请将文件保存为 UTF-8 CSV 后重试。'
  } finally { if (token === generation) reading.value = false }
}

async function submit(stage: 'preflight' | 'commit') {
  if (!ready.value || (stage === 'commit' && !canCommit.value)) return
  const token = generation
  const data = {
    batch_id: props.batchId, source_record_key: sourceKey.value.trim(), source_version_key: sourceVersion.value.trim(),
    source_reference: reference.value.trim() || undefined, csv_text: csv.value,
    preview_token: stage === 'commit' ? report.value?.preview_token : undefined,
  }
  clearReport()
  if (new TextEncoder().encode(JSON.stringify(data)).length > maxRequestBytes) {
    failure.value = '本批数据超过提交大小，请拆分 CSV。'
    return
  }
  busy.value = stage
  try {
    const response = await request<TaxReport>(`${base}${stage}/`, 'POST', data)
    if (token !== generation) return
    report.value = response
    if (response.committed) emit('imported')
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally { busy.value = undefined }
}
</script>

<template>
  <a-button @click="open = true">批量回填税额</a-button>
  <a-modal :open="open" title="批量回填税额" :width="800" wrap-class-name="business-dialog"
    :closable="!busy" :mask-closable="false" :keyboard="!busy" @cancel="!busy && (open = false)">
    <div class="business-actions">
      <strong>{{ batchLabel }}</strong>
      <a-tag v-if="historical">历史批次版本</a-tag>
      <a-button size="small" type="link" :href="base + 'template/'">下载税额模板</a-button>
    </div>
    <p class="muted">从应发交接表取工资结果编号和应发指纹。请填写稳定来源行标识和财务确认税额，零税额填写 0。</p>
    <details class="tax-import-help">
      <summary>税额更正填写说明</summary>
      <p>更正时同时填写前版税额记录编号和更正原因，并使用新的财务来源版本。已确认实发继续采用冻结税额。</p>
    </details>
    <a-form layout="vertical" :colon="false" :disabled="!!busy">
      <a-form-item label="选择税额 CSV" html-for="tax-import-file" required>
        <input id="tax-import-file" name="tax_csv" type="file" accept=".csv,text/csv" aria-describedby="tax-import-file-help"
          :aria-invalid="!!fileError" :disabled="!!busy" @change="chooseFile" />
        <div id="tax-import-file-help" class="muted">UTF-8 CSV，最多 48 KiB、200 条。</div>
        <div class="muted tax-import-name" aria-live="polite">{{ reading ? '正在读取…' : fileName ? `已读取 ${fileName}` : '' }}</div>
        <a-alert v-if="fileError" class="business-alert" type="error" show-icon :message="fileError" />
      </a-form-item>
      <div class="business-grid">
        <a-form-item label="来源记录编号" html-for="tax-import-source" required>
          <a-input id="tax-import-source" v-model:value="sourceKey" name="source_record_key" :maxlength="128"
            :disabled="!!busy" autocomplete="off" :spellcheck="false" />
        </a-form-item>
        <a-form-item label="来源版本" html-for="tax-import-version" required>
          <a-input id="tax-import-version" v-model:value="sourceVersion" name="source_version_key" :maxlength="64"
            :disabled="!!busy" autocomplete="off" :spellcheck="false" />
        </a-form-item>
      </div>
      <a-form-item label="来源说明" html-for="tax-import-reference">
        <a-input id="tax-import-reference" v-model:value="reference" name="source_reference" :maxlength="255"
          :disabled="!!busy" autocomplete="off" />
      </a-form-item>
    </a-form>
    <a-alert v-if="failure || report?.file_error" class="business-alert" type="error" show-icon :message="failure || report?.file_error" />
    <template v-if="report?.rows.length">
      <a-alert v-if="report.committed" class="business-alert" type="success" show-icon role="status"
        :message="`已处理 ${report.rows.length} 条税额回填。`" />
      <a-alert v-else-if="report.ok" class="business-alert" type="info" show-icon role="status"
        :message="`预检通过，共 ${report.rows.length} 条。`" />
      <a-alert v-else class="business-alert" type="warning" show-icon message="请按文件行修正后重新预检。" />
      <div class="tax-import-table" role="region" aria-label="税额逐行结果" tabindex="0">
        <table aria-label="税额逐行核对">
          <thead><tr><th scope="col">文件行</th><th scope="col">工资结果</th><th scope="col">来源行</th><th scope="col">税额</th><th scope="col">状态及说明</th></tr></thead>
          <tbody><tr v-for="row in report.rows" :key="row.line">
            <td>{{ row.line }}</td><td>{{ row.payroll_record_id ?? '—' }}</td><td translate="no">{{ row.source_line_key ?? '—' }}</td>
            <td class="tax-import-amount">{{ row.tax_amount ?? '—' }}</td>
            <td>{{ report.committed && row.status === 'READY' ? '已回填' : rowLabels[row.status] }}<span v-if="row.tax_input_id"> · 税额 #{{ row.tax_input_id }}</span><div v-if="row.messages.length" class="muted">{{ row.messages.join(' · ') }}</div></td>
          </tr></tbody>
        </table>
      </div>
    </template>
    <template #footer>
      <a-button :disabled="!!busy" @click="open = false">关闭</a-button>
      <a-button :loading="busy === 'preflight'" :disabled="!ready" @click="submit('preflight')">预检税额</a-button>
      <a-button type="primary" :loading="busy === 'commit'" :disabled="!canCommit" @click="submit('commit')">提交税额</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.tax-import-help { margin-bottom: 12px; }
.tax-import-name { overflow-wrap: anywhere; }
#tax-import-file { display: block; max-width: 100%; }
#tax-import-file:focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
.tax-import-table { max-height: 280px; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: 8px; }
.tax-import-table table { width: 100%; border-collapse: collapse; }
.tax-import-table :is(th, td) { padding: 6px 10px; border-bottom: 1px solid var(--line); text-align: start; overflow-wrap: anywhere; }
.tax-import-amount { white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>
