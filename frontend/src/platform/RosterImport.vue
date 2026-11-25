<script setup lang="ts">
/** 首次入职整批办理。文件与预检结果只在本次窗口保留。 */
import { ref } from 'vue'
import { downloadAttachment, errorMessage, request } from './api'

type Report = {ok:boolean; committed:boolean; preview_token:string|null; file_error:string|null;
  rows:{line:number; full_name?:string; status:'READY'|'REUSE'|'ERROR'; messages:string[]}[]}
const emit = defineEmits<{ saved:[] }>()
const opened = ref(false), busy = ref(false), source = ref(''), file = ref<File>(), report = ref<Report>(), error = ref('')
const base = '/api/hr/employees/import/'
function resetPreview() { report.value = undefined; error.value = '' }
function changeFile(event:Event) {
  resetPreview()
  file.value = (event.target as HTMLInputElement).files?.[0]
}
function open() {
  resetPreview(); source.value = ''; file.value = undefined; opened.value = true
}
async function download() {
  try { await downloadAttachment(base+'template/', 'mboss-roster-v2.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet') }
  catch (err) { error.value = errorMessage(err) }
}
async function submit(commit:boolean) {
  const selected = file.value
  if (!selected || busy.value) return
  if (selected.size > 512 * 1024) { error.value = '请选择不超过 512 KiB 的 .xlsx 文件。'; return }
  busy.value = true; error.value = ''
  try {
    const reader = new FileReader()
    const data = await new Promise<string>((resolve,reject) => {
      reader.onload = () => resolve(String(reader.result).split(',')[1])
      reader.onerror = () => reject(reader.error)
      reader.readAsDataURL(selected)
    })
    const result = await request<Report>(base+(commit?'commit/':'preflight/'), 'POST', {
      source_record_key:source.value.trim(), workbook_data:data, ...(commit ? {preview_token:report.value?.preview_token} : {}),
    })
    report.value = result
    if (result.committed) emit('saved')
  } catch (err) { report.value = undefined; error.value = errorMessage(err) }
  finally { busy.value = false }
}
</script>
<template>
  <a-button @click="open">批量导入</a-button>
  <a-modal v-model:open="opened" title="批量导入花名册" :width="680" destroy-on-close
    :closable="!busy" :keyboard="!busy" :mask-closable="false">
    <p>同一份台账再次导入时，保留原台账标识和人员行标识。再次入职请在离职花名册办理「再入职」。</p>
    <a-button @click="download">下载 Excel 模板</a-button>
    <details class="instructions"><summary>模板填写说明</summary>
      <p>前六列填写原人员行标识、姓名、部门编码、岗位编码、用工类型和入职日期。用工类型从模板选择，系统生成工号。每批最多 200 人。</p>
      <p>后六列可填本人手机号、家庭地址、紧急联系人及电话、证件类型和号码。号码请用文本格式。居民身份证类型填 CN_ID。底薪在工资标准中维护。</p>
    </details>
    <div class="inputs">
      <label>来源台账标识<a-input v-model:value="source" maxlength="128" placeholder="例如 HR-2026" :disabled="busy || report?.committed" @input="resetPreview" /></label>
      <label>首次入职工作簿<input type="file" accept=".xlsx" :disabled="busy || report?.committed" @change="changeFile" /></label>
    </div>
    <a-alert v-if="error || report?.file_error" type="error" show-icon :message="error || report?.file_error" role="alert" />
    <div v-if="report?.rows.length" class="results" aria-live="polite">
      <strong>{{ report.committed ? '导入完成' : report.ok ? '预检通过' : '请修正错误行并重新预检' }}</strong>
      <table><thead><tr><th>Excel 行</th><th>姓名</th><th>处理结果</th></tr></thead>
        <tbody><tr v-for="row in report.rows" :key="row.line"><td>{{ row.line }}</td><td>{{ row.full_name || '—' }}</td>
          <td>{{ row.status==='ERROR' ? row.messages.join(' ') : row.status==='REUSE' ? '已导入，沿用原任用' : report.committed ? '已建档' : '待建档' }}</td></tr></tbody>
      </table>
    </div>
    <template #footer><a-button :disabled="busy" @click="opened=false">关闭</a-button>
      <a-button v-if="!report?.committed" type="primary" :loading="busy" :disabled="!file || !source.trim()"
        @click="submit(Boolean(report?.ok))">{{ report?.ok ? '确认导入' : '预检文件' }}</a-button></template>
  </a-modal>
</template>
<style scoped>
.instructions,.inputs,.results{margin-block:16px}.inputs{display:grid;gap:12px}.inputs label{display:grid;gap:4px}
.results{max-height:38vh;overflow:auto}.results table{width:100%;border-collapse:collapse;margin-top:8px}
.results th,.results td{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
</style>
