<script setup lang="ts">
/** 花名册和薪资工作簿共用上传、预检和结果表。切换模板时清空本次文件与报告。 */
import { computed, ref } from 'vue'
import UiIcon from '../shared/UiIcon.vue'
import { downloadAttachment, errorMessage, request } from './api'
import { display } from './businessResources'
import { employeeNumberHint } from './rosterFields'
import PayrollImportReview, { type PayrollReviewRow } from './PayrollImportReview.vue'

type Kind = 'roster'|'wage'|'social'
const props = defineProps<{kinds?:('wage'|'social')[]; employeeDetailOpen?:boolean}>()
const kind = ref<Kind>('roster')
const labels = {roster:'首次入职', wage:'工资标准', social:'社保账单'}
const payroll = computed(()=>Boolean(props.kinds?.length))
type Report = {ok:boolean; committed:boolean; preview_token:string|null; partial_token?:string|null; file_error:string|null;
  rows:(PayrollReviewRow & {full_name?:string; department_code?:string; position_code?:string;
    input_employee_no?:string; department_name?:string; position_name?:string; manager_label?:string;
    auto_number?:boolean; suggested_employee_no?:string; can_skip_manager?:boolean; manager_skipped?:boolean;
    employment_type_code?:string; hired_on?:string; assignment_id?:number})[]}
const emit = defineEmits<{ saved:[]; viewEmployee:[assignmentId:number] }>()
const opened = ref(false), busy = ref(false), source = ref(''), file = ref<File>(), report = ref<Report>(), error = ref('')
const quick = ref(false), picker = ref<HTMLInputElement>()
const skipLines = ref<number[]>([])
const errorsOnly = ref(false)
// 原入口也会识别八列表头，回执始终按实际上传的格式展示。
const byNumber = computed(()=>report.value?.rows[0]?.input_employee_no !== undefined)
const counts = computed(()=>{
  const value = {READY:0, REUSE:0, ERROR:0, generated:0, unbound:0}
  for (const row of report.value?.rows ?? []) {
    value[row.status]++
    if (row.status==='READY' && row.auto_number) value.generated++
    if (row.status==='READY' && row.manager_skipped) value.unbound++
  }
  return value
})
// 只有花名册的有效部分预检凭据可以开启此操作。筛选仅影响屏幕展示，不改变待写入集合。
const mixedRoster = computed(()=>kind.value==='roster' && counts.value.ERROR>0 && counts.value.READY>0)
const partialReady = computed(()=>mixedRoster.value && !report.value?.ok && !report.value?.committed && !!report.value?.partial_token)
const shownRows = computed(()=>{
  const rows=report.value?.rows ?? []
  return errorsOnly.value ? rows.filter(row=>row.status==='ERROR') : rows
})
const base = computed(()=>kind.value==='roster'?'/api/hr/employees/import/':'/api/hr/payroll-import/'+kind.value+'/')
function select(value:Kind) {kind.value=value; source.value=''; file.value=undefined; resetPreview()}
function resetPreview() { report.value = undefined; error.value = ''; skipLines.value = []; errorsOnly.value = false }
// 仅对本次文件中服务端明确允许的行暂缓绑定。每次勾选或撤回都立即作废旧凭据。
function toggleManager(row:Report['rows'][number]) {
  if (busy.value || !byNumber.value || report.value?.committed || !(row.can_skip_manager || row.manager_skipped)) return
  skipLines.value = skipLines.value.includes(row.line)
    ? skipLines.value.filter(line=>line!==row.line)
    : [...skipLines.value,row.line].sort((a,b)=>a-b)
  void submit(false)
}
function changeFile(event:Event) {
  resetPreview()
  const input = event.target as HTMLInputElement
  file.value = input.files?.[0]
  if (quick.value && file.value) {
    input.value = ''
    void submit(false)
  }
}
function switchTemplate(useQuick:boolean) {
  if (busy.value) return
  select('roster')
  quick.value = useQuick
}
function open() {
  select(props.kinds?.[0]??'roster')
  quick.value = !payroll.value && window.matchMedia('(min-width: 761px)').matches
  opened.value=true
}
function close() {
  if (busy.value) return
  opened.value=false
  select('roster')
}
async function download() {
  const name = quick.value ? 'mboss-employee-roster.xlsx' : 'mboss-'+kind.value+(payroll.value ? '-v2.xlsx' : '-v4.xlsx')
  try { await downloadAttachment(base.value+(quick.value?'upload-template/':'template/'), name,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet') }
  catch (err) { error.value = errorMessage(err) }
}
async function submit(commit:boolean, partial=false) {
  const selected = file.value
  if (!selected || busy.value) return
  if (partial && (!commit || !partialReady.value)) return
  const token = partial ? report.value?.partial_token : report.value?.preview_token
  if (commit && (!token || report.value?.committed || (!partial && !report.value?.ok))) return
  if (!commit && report.value) {
    report.value.ok = false
    report.value.preview_token = null
    report.value.partial_token = null
  }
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
      source_record_key:source.value.trim(), workbook_data:data, ...(commit ? {preview_token:token} : {}),
      ...(partial ? {allow_partial:true} : {}),
      ...(kind.value==='roster' && skipLines.value.length ? {skip_manager_lines:skipLines.value} : {}),
    })
    report.value = result
    errorsOnly.value = false
    skipLines.value = result.rows.filter(row=>row.manager_skipped).map(row=>row.line)
    if (result.committed) emit('saved')
  } catch (err) { resetPreview(); error.value = errorMessage(err) }
  finally { busy.value = false }
}
</script>
<template>
  <a-button @click="open">{{ payroll ? '工资社保导入' : '批量导入' }}</a-button>
  <!-- 查看员工时将焦点交给档案抽屉，避免弹窗退场后把键盘焦点抢回列表。 -->
  <a-modal :open="opened && !employeeDetailOpen" :title="payroll?'工资社保导入':'批量导入花名册'" :width="quick || byNumber ? 940 : 680" :destroy-on-close="!opened"
    :focus-trigger-after-close="!employeeDetailOpen" @cancel="close"
    :closable="!busy" :keyboard="!busy" :mask-closable="false">
    <p v-if="!payroll && report?.committed" class="receipt-source">{{ byNumber ? '八列花名册' : '来源台账 '+source }} · {{ file?.name }}</p>
    <section v-else-if="quick" class="quick-upload" aria-label="一键上传员工花名册">
      <div class="upload-heading">
        <strong>八列花名册</strong>
        <a-button type="link" :disabled="busy" @click="switchTemplate(false)">原模板导入</a-button>
      </div>
      <p>姓名、手机号码、工号、人员类型、部门、职务、直属上级、入职日期</p>
      <p>已有工号直接沿用，工号留空时自动生成。确认导入前请核对预生成工号。</p>
      <div class="upload-actions">
        <input ref="picker" type="file" hidden accept=".xlsx" aria-label="八列花名册工作簿" :disabled="busy" @change="changeFile" />
        <a-button :type="report?.ok || partialReady ? 'default' : 'primary'" :disabled="busy" @click="picker?.click()">
          <template #icon><UiIcon name="upload" /></template>{{ file ? '重新选择文件' : '一键上传 Excel' }}
        </a-button>
        <a-button :disabled="busy" @click="download"><template #icon><UiIcon name="download" /></template>下载八列模板</a-button>
        <span>{{ file?.name || '支持 .xlsx，每次最多 200 人、512 KiB' }}</span>
      </div>
      <details class="upload-help">
        <summary>填写说明</summary>
        <p>保留工号列，有前导零的工号请设为文本。部门填已启用的部门名称，职务填该部门下的岗位名称。人员类型可填正式员工、试用期、实习生或兼职。</p>
        <p>{{ employeeNumberHint }} 转正时可填写正式工号，也可稍后在「编辑档案」中修改。</p>
        <p>手机号码选填，填写时请用 11 位中国大陆手机号。入职日期用 Excel 日期或 YYYY-MM-DD。旧表中的「序列」列会跳过。</p>
        <p>直属上级可留空，或填同表人员、在职员工的姓名或工号，上级可排在后面。多人可以填同一位上级。姓名对应多个工号时，请填上级工号。查不到上级时可更正后重新上传，也可逐行勾选「暂不绑定」，系统会重新预检，建档后可在「编辑档案」补录。</p>
        <p>仅用于首次入职，已导入的相同记录会跳过。再次入职请在离职花名册办理「再入职」。</p>
      </details>
    </section>
    <template v-else>
      <a-button v-if="!payroll" class="desktop-only" type="link" :disabled="busy" @click="switchTemplate(true)">切换到八列上传</a-button>
      <fieldset v-if="payroll" class="kinds"><legend>导入内容</legend>
        <label v-for="k in kinds" :key="k"><input type="radio" :checked="kind===k" :disabled="busy" @change="select(k)" /> {{ labels[k] }}</label>
      </fieldset>
      <p v-if="!payroll">同一份台账再次导入时，保留原台账标识和人员行标识。再次入职请在离职花名册办理「再入职」。</p>
      <p v-else>每行填写一名员工的{{labels[kind]}}。预检时可展开核对金额，导入后点「查看原单」逐人确认。</p>
      <a-button @click="download">下载 Excel 模板</a-button>
      <details class="instructions"><summary>模板填写说明</summary>
        <template v-if="!payroll"><p>前六列填写原人员行标识、姓名、部门编码、岗位编码、用工类型和入职日期。用工类型可选正式员工、试用期、实习生或兼职。每批最多 200 人，工号由系统生成。旧版英文模板也可继续使用。</p>
        <p>{{ employeeNumberHint }} 如需沿用已有工号，请使用八列花名册。</p>
        <p>本人和紧急联系人手机号填写 11 位中国大陆手机号。手机号、证件号码均用文本格式，居民身份证类型填 CN_ID。末列可填个人岗级，留空按办理时的岗位默认值登记。底薪在工资标准中维护。</p></template>
        <p v-else-if="kind==='wage'">工号使用文本格式。填写生效日及适用的工资和补贴，截止日可留空。调薪时填前版版本号及更正原因。每批最多 200 行。</p>
        <p v-else>所属月填 YYYY-MM。按实际账单逐项填个人和单位的养老、医疗、失业，确认为零填 0。基数可按账单填写。更正时填写前版版本号和原因，每批最多 200 行。</p>
      </details>
      <div class="inputs">
        <label>来源台账标识<a-input v-model:value="source" maxlength="128" placeholder="例如 HR-2026" :disabled="busy || report?.committed" @input="resetPreview" /></label>
        <label :key="kind">{{labels[kind]}}工作簿<input type="file" accept=".xlsx" :disabled="busy || report?.committed" @change="changeFile" /></label>
      </div>
    </template>
    <a-alert v-if="!error && !payroll && report?.file_error" type="error" show-icon role="alert"
      message="文件检查未通过，未写入花名册" :description="report.file_error" />
    <a-alert v-else-if="error || report?.file_error" type="error" show-icon :message="error || report?.file_error" role="alert" />
    <div v-if="report?.rows.length" class="results" :class="{'roster-report':!payroll, 'upload-results':byNumber}" aria-live="polite">
      <div class="result-heading">
        <strong>{{ report.committed ? (mixedRoster?'部分导入完成':'导入完成') : report.ok ? '预检通过' : partialReady ? '部分通过预检' : busy ? '正在重新预检…' : '请处理错误行' }}</strong>
        <span v-if="!payroll">共 {{ report.rows.length }} 人 · {{ report.committed ? '已建档' : '待建档' }} {{ counts.READY }} · 已导入 {{ counts.REUSE }}<template v-if="counts.generated"> · {{ report.committed ? '自动生成' : '预生成' }}工号 {{ counts.generated }}</template><b v-if="counts.ERROR"> · 错误 {{ counts.ERROR }}</b></span>
        <a-button v-if="!payroll && counts.ERROR && counts.ERROR<report.rows.length" size="small" :disabled="busy" :aria-pressed="errorsOnly"
          @click="errorsOnly=!errorsOnly">{{ errorsOnly ? '查看全部行' : '仅看错误行' }}</a-button>
      </div>
      <p v-if="mixedRoster && report.committed" class="partial-note">
        {{ counts.ERROR }} 行未导入。请按 Excel 行号修正后重新上传，已导入的相同记录不会重复建档。
      </p>
      <p v-else-if="partialReady" class="partial-note">
        {{ errorsOnly ? '当前仅显示错误行。' : '' }}确认后仅为通过预检的 {{ counts.READY }} 人建档，错误行和已导入的记录会跳过。
      </p>
      <PayrollImportReview v-if="kind!=='roster'" :rows="report.rows" :committed="report.committed" :kind="kind"
        @denied="resetPreview(); error='原单的读取权限已变化，请重新预检。'" />
      <div v-else :key="String(errorsOnly)" class="roster-scroll">
      <table class="roster-results"><thead><tr><th scope="col">Excel 行</th><th scope="col">{{ byNumber ? '姓名 / 工号' : '姓名' }}</th>
        <th scope="col">{{ byNumber ? '部门 / 职务' : '部门 / 岗位编码' }}</th><th scope="col">用工类型 / 入职日</th>
        <th v-if="byNumber" scope="col">直属上级</th>
        <th scope="col">处理结果</th></tr></thead>
        <tbody><tr v-for="row in shownRows" :key="row.line"><td class="line"><span class="mobile-label" aria-hidden="true">Excel 行 </span>{{ row.line }}</td>
          <td class="person">{{ row.full_name || '—' }}
            <small v-if="!report.committed && row.auto_number && row.suggested_employee_no" class="auto-no">
              {{ row.status==='REUSE' ? '已有工号' : '预生成工号' }} {{ row.suggested_employee_no }}
            </small>
            <small v-else-if="row.employee_no || row.input_employee_no">{{ row.auto_number && row.status==='READY' ? '自动生成工号' : '工号' }} {{ row.employee_no || row.input_employee_no }}</small>
            <small v-else-if="row.auto_number && !report.committed && row.status==='READY'">自动生成工号</small>
          </td>
          <td v-if="byNumber">{{ row.department_name || '—' }}<br/>{{ row.position_name || '—' }}</td>
          <td v-else><span class="mobile-label" aria-hidden="true">部门 / 岗位编码</span>{{ row.department_code || '—' }}<br/>{{ row.position_code || '—' }}</td>
            <td><span class="mobile-label" aria-hidden="true">用工类型 / 入职日</span>{{ display('employment_type_code',row.employment_type_code) }}<br/><time v-if="row.hired_on" :datetime="row.hired_on">{{ row.hired_on }}</time></td>
          <td v-if="byNumber">
            <template v-if="row.manager_skipped && report.committed && row.status==='READY'">
              <strong class="unbound">未绑定上级</strong><small>原填 {{ row.manager_label }}</small>
            </template>
            <template v-else>{{ row.manager_label || '—' }}</template>
            <label v-if="!report.committed && (row.can_skip_manager || row.manager_skipped)" class="manager-choice">
              <input type="checkbox" :checked="skipLines.includes(row.line)" :disabled="busy"
                :aria-label="'第 '+row.line+' 行暂不绑定直属上级'" @change="toggleManager(row)" />暂不绑定
            </label>
          </td>
          <td class="outcome" :data-state="row.status"><span>{{ row.status==='ERROR' ? row.messages.join(' ') : row.status==='REUSE' ? '已导入，沿用原任用' : report.committed ? '已建档' : '待建档' }}</span>
            <a-button v-if="report.committed && row.status!=='ERROR' && row.assignment_id" type="link" size="small"
              @click="emit('viewEmployee', row.assignment_id)">查看员工档案</a-button></td></tr></tbody>
      </table>
      </div>
    </div>
    <template #footer>
      <span v-if="(quick || byNumber) && !report?.committed" class="upload-note" role="status">
        <strong v-if="counts.unbound" class="unbound">{{ counts.unbound }} 人暂不绑定上级 · </strong>
        {{ busy ? (report?.ok || partialReady ? '正在导入…' : '正在预检…') : '确认导入后才会写入花名册' }}
      </span>
      <a-button :disabled="busy" @click="close">关闭</a-button>
      <a-button v-if="report?.committed && mixedRoster" type="primary" @click="file=undefined; resetPreview()">继续上传</a-button>
      <a-button v-else-if="partialReady" type="primary" :loading="busy" @click="submit(true,true)">仅导入通过的 {{ counts.READY }} 人</a-button>
      <a-button v-else-if="!report?.committed && (!quick || report?.ok)" type="primary" :loading="busy" :disabled="!file || (!quick && !source.trim())"
        @click="submit(Boolean(report?.ok))">{{ report?.ok ? '确认导入' : '预检文件' }}</a-button></template>
  </a-modal>
</template>
<style scoped>
.quick-upload{padding:14px 18px;background:var(--canvas);border:1px solid var(--line);border-radius:12px;margin:12px 0}
.upload-heading,.upload-actions,.result-heading{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.upload-heading,.result-heading{justify-content:space-between}.upload-heading strong{font-size:16px}
.upload-heading .ant-btn{padding-inline:0}.quick-upload p{margin:4px 0 12px}
.upload-actions span,.upload-help,.upload-note,.result-heading span{font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.upload-help{margin-top:12px}.upload-help summary{cursor:pointer;width:fit-content}.upload-help p{margin:6px 0}
.upload-note{margin-inline-end:16px}
.manager-choice{display:flex;gap:6px;align-items:center;margin-top:6px;min-height:26px;cursor:pointer;color:var(--primary);font-size:13px}
.manager-choice input{margin:0;accent-color:var(--primary);width:16px;height:16px}
.unbound{color:var(--el-color-warning-text);display:inline-block}
.unbound+small{display:block;color:var(--muted)}
.person small.auto-no{color:var(--web-blue,var(--primary))}
.upload-results .roster-results{table-layout:fixed}
.roster-results th{position:sticky;top:0;background:var(--canvas);z-index:1}
.upload-results th:first-child{width:84px}.upload-results th:last-child{width:24%}
.roster-results .outcome[data-state="READY"]{color:var(--success)}
.roster-results .outcome[data-state="ERROR"],.result-heading b{color:var(--el-color-danger-text,#b42318)}
.instructions,.inputs,.results{margin-block:16px}.inputs{display:grid;gap:12px}.inputs label{display:grid;gap:4px}
.results{max-height:38vh;overflow:auto}.results table{width:100%;border-collapse:collapse;margin-top:8px}
.results th,.results td{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.results time{white-space:nowrap;font-variant-numeric:tabular-nums}
.results.roster-report{max-height:none;overflow:visible}.receipt-source{color:var(--muted);overflow-wrap:anywhere}
.roster-scroll{max-height:38vh;overflow:auto}
.partial-note{margin:var(--space-2) 0;padding:var(--space-2) var(--space-3);border-radius:var(--radius-md);background:var(--tone-amber-bg);color:var(--tone-amber-fg);font-size:var(--el-font-size-small)}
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
