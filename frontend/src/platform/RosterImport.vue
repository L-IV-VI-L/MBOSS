<script setup lang="ts">
/** 花名册和薪资工作簿共用上传、预检和结果表。切换模板时清空本次文件与报告。 */
import { computed, ref } from 'vue'
import { downloadAttachment, errorMessage, request } from './api'
import { display } from './businessResources'
import PayrollImportReview, { type PayrollReviewRow } from './PayrollImportReview.vue'

type Kind = 'roster'|'wage'|'social'
const props = defineProps<{kinds?:('wage'|'social')[]; employeeDetailOpen?:boolean}>()
const kind = ref<Kind>('roster')
const labels = {roster:'首次入职', wage:'工资标准', social:'社保账单'}
const payroll = computed(()=>Boolean(props.kinds?.length))
type Report = {ok:boolean; committed:boolean; preview_token:string|null; file_error:string|null;
  rows:(PayrollReviewRow & {full_name?:string; department_code?:string; position_code?:string;
    employment_type_code?:string; hired_on?:string; assignment_id?:number})[]}
const emit = defineEmits<{ saved:[]; viewEmployee:[assignmentId:number] }>()
const opened = ref(false), busy = ref(false), source = ref(''), file = ref<File>(), report = ref<Report>(), error = ref('')
const base = computed(()=>kind.value==='roster'?'/api/hr/employees/import/':'/api/hr/payroll-import/'+kind.value+'/')
function select(value:Kind) {kind.value=value; source.value=''; file.value=undefined; resetPreview()}
function resetPreview() { report.value = undefined; error.value = '' }
function changeFile(event:Event) {
  resetPreview()
  file.value = (event.target as HTMLInputElement).files?.[0]
}
function open() {
  select(props.kinds?.[0]??'roster'); opened.value=true
}
function close() {
  opened.value=false
  select('roster')
}
async function download() {
  try { await downloadAttachment(base.value+'template/', 'mboss-'+kind.value+(payroll.value ? '-v2.xlsx' : '-v4.xlsx'),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet') }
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
    const result = await request<Report>(base.value+(commit?'commit/':'preflight/'), 'POST', {
      source_record_key:source.value.trim(), workbook_data:data, ...(commit ? {preview_token:report.value?.preview_token} : {}),
    })
    report.value = result
    if (result.committed) emit('saved')
  } catch (err) { report.value = undefined; error.value = errorMessage(err) }
  finally { busy.value = false }
}
</script>
<template>
  <a-button @click="open">{{ payroll ? '工资社保导入' : '批量导入' }}</a-button>
  <a-modal :open="opened && !employeeDetailOpen" :title="payroll?'工资社保导入':'批量导入花名册'" :width="680" :destroy-on-close="!opened"
    @cancel="close"
    :closable="!busy" :keyboard="!busy" :mask-closable="false">
    <p v-if="!payroll && report?.committed" class="receipt-source">来源台账 {{ source }} · {{ file?.name }}</p>
    <template v-else>
      <fieldset v-if="payroll" class="kinds"><legend>导入内容</legend>
        <label v-for="k in kinds" :key="k"><input type="radio" :checked="kind===k" :disabled="busy" @change="select(k)" /> {{ labels[k] }}</label>
      </fieldset>
      <p v-if="!payroll">同一份台账再次导入时，保留原台账标识和人员行标识。再次入职请在离职花名册办理「再入职」。</p>
      <p v-else>每行填写一名员工的{{labels[kind]}}。预检时可展开核对金额，导入后点「查看原单」逐人确认。</p>
      <a-button @click="download">下载 Excel 模板</a-button>
      <details class="instructions"><summary>模板填写说明</summary>
        <template v-if="!payroll"><p>前六列填写原人员行标识、姓名、部门编码、岗位编码、用工类型和入职日期。用工类型可选正式员工、试用期、实习生或兼职。每批最多 200 人，工号由系统生成。旧版英文模板也可继续使用。</p>
        <p>本人和紧急联系人手机号填写 11 位中国大陆手机号。手机号、证件号码均用文本格式，居民身份证类型填 CN_ID。末列可填个人岗级，留空按办理时的岗位默认值登记。底薪在工资标准中维护。</p></template>
        <p v-else-if="kind==='wage'">工号使用文本格式。填写生效日及适用的工资和补贴，截止日可留空。调薪时填前版版本号及更正原因。每批最多 200 行。</p>
        <p v-else>所属月填 YYYY-MM。按实际账单逐项填个人和单位的养老、医疗、失业，确认为零填 0。基数可按账单填写。更正时填写前版版本号和原因，每批最多 200 行。</p>
      </details>
      <div class="inputs">
        <label>来源台账标识<a-input v-model:value="source" maxlength="128" placeholder="例如 HR-2026" :disabled="busy || report?.committed" @input="resetPreview" /></label>
        <label :key="kind">{{labels[kind]}}工作簿<input type="file" accept=".xlsx" :disabled="busy || report?.committed" @change="changeFile" /></label>
      </div>
    </template>
    <a-alert v-if="error || report?.file_error" type="error" show-icon :message="error || report?.file_error" role="alert" />
    <div v-if="report?.rows.length" class="results" :class="{'roster-receipt':!payroll && report.committed}" aria-live="polite">
      <strong>{{ report.committed ? '导入完成' : report.ok ? '预检通过' : '请修正错误行并重新预检' }}</strong>
      <PayrollImportReview v-if="kind!=='roster'" :rows="report.rows" :committed="report.committed" :kind="kind"
        @denied="resetPreview(); error='原单的读取权限已变化，请重新预检。'" />
      <table v-else class="roster-results"><thead><tr><th scope="col">Excel 行</th><th scope="col">姓名</th>
        <th scope="col">部门 / 岗位编码</th><th scope="col">用工类型 / 入职日</th>
        <th scope="col">处理结果</th></tr></thead>
        <tbody><tr v-for="row in report.rows" :key="row.line"><td class="line"><span class="mobile-label" aria-hidden="true">Excel 行 </span>{{ row.line }}</td>
          <td class="person">{{ row.full_name || '—' }}<small v-if="row.employee_no">工号 {{ row.employee_no }}</small></td>
          <td><span class="mobile-label" aria-hidden="true">部门 / 岗位编码</span>{{ row.department_code || '—' }}<br/>{{ row.position_code || '—' }}</td>
            <td><span class="mobile-label" aria-hidden="true">用工类型 / 入职日</span>{{ display('employment_type_code',row.employment_type_code) }}<br/><time v-if="row.hired_on" :datetime="row.hired_on">{{ row.hired_on }}</time></td>
          <td class="outcome"><span>{{ row.status==='ERROR' ? row.messages.join(' ') : row.status==='REUSE' ? '已导入，沿用原任用' : report.committed ? '已建档' : '待建档' }}</span>
            <a-button v-if="report.committed && row.assignment_id" type="link" size="small"
              @click="emit('viewEmployee', row.assignment_id)">查看员工档案</a-button></td></tr></tbody>
      </table>
    </div>
    <template #footer><a-button :disabled="busy" @click="close">关闭</a-button>
      <a-button v-if="!report?.committed" type="primary" :loading="busy" :disabled="!file || !source.trim()"
        @click="submit(Boolean(report?.ok))">{{ report?.ok ? '确认导入' : '预检文件' }}</a-button></template>
  </a-modal>
</template>
<style scoped>
.instructions,.inputs,.results{margin-block:16px}.inputs{display:grid;gap:12px}.inputs label{display:grid;gap:4px}
.results{max-height:38vh;overflow:auto}.results table{width:100%;border-collapse:collapse;margin-top:8px}
.results th,.results td{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.results time{white-space:nowrap;font-variant-numeric:tabular-nums}
.results.roster-receipt{max-height:none;overflow:visible}.receipt-source{color:var(--muted);overflow-wrap:anywhere}
.person small,.outcome .ant-btn{display:block}.person small{color:var(--muted);font-variant-numeric:tabular-nums}.outcome .ant-btn{padding-inline:0}
.mobile-label{display:none}
/* 窄屏逐人核对，姓名与行号在首行。保留表头供读屏按列理解任职资料。 */
@media(max-width:560px){
  .roster-results thead{position:absolute;width:1px;height:1px;clip-path:inset(50%);overflow:hidden}
  .roster-results tbody{display:block}
  .roster-results tbody tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 12px;border-bottom:1px solid var(--line);padding:10px 0}
  .roster-results tbody td{padding:0;border:0}
  .roster-results .person{grid-area:1 / 1;font-weight:600}
  .roster-results .line{grid-area:1 / 2;text-align:end;color:var(--muted)}
  .roster-results .mobile-label{display:block;color:var(--muted);font-size:13px}
  .roster-results .line .mobile-label{display:inline}
  .roster-results .outcome{grid-column:1 / -1}
}
.kinds{border:0;padding:0;margin:0 0 12px}.kinds legend{font-weight:600;margin-bottom:5px}.kinds label{display:inline-flex;align-items:center;gap:4px;padding:5px 12px 5px 0}
</style>
