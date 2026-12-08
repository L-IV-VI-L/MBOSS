<script setup lang="ts">
/** HR 预览原表的月份、人员、汇总及打卡明细，员工匹配沿用本月获授权的任职候选。 */
import { computed, ref } from 'vue'
import type { Page } from '../shared/types'
import { allPages, errorMessage, request } from './api'

type EmployeeRow = {
  line:number; name:string; number:string; department:string; group:string; employment_status:string
  position:string; hired_on:string; left_on:string; identity_issue:string; metrics:Record<string,string>
  days:string[][]; note_images:{cell:string; image?:string}[]
}
type Report = {sheet:string; format_name:string; period:string; dates:string[]; day_fields:string[];
  metric_groups:Record<string,string>; rows:EmployeeRow[]; images:Record<string,string>}
type Candidate = {id:number; employee_no?:string; full_name?:string}
type FileResponse = Report | {sheets:string[]} | {file_error:string}
const emit = defineEmits<{ ledger:[month:string, number:string] }>()
const props=defineProps<{ canLookup:boolean; scopeMonth?:string; department?:string }>()
const opened=ref(false), busy=ref(false), matching=ref(false), rosterFailed=ref(false)
const selected=ref<File>(), sheets=ref<string[]>([]), report=ref<Report>(), detail=ref<EmployeeRow>()
const search=ref(''), needsReview=ref(false), sourceFilter=ref(''), error=ref('')
const candidates=ref(new Map<string,Candidate[]>())
let generation=0
const comparison=ref<Report>(), otherFile=ref<File>(), otherSheets=ref<string[]>([])
const otherError=ref(''), otherBusy=ref(false)
const comparisonFilter=ref('')
let otherGeneration=0
function clearOther() {
  otherGeneration++; comparison.value=undefined; otherFile.value=undefined
  otherSheets.value=[]; otherError.value=''; otherBusy.value=false; comparisonFilter.value=''
}

function clear() {
  clearOther()
  generation++; selected.value=undefined; sheets.value=[]; report.value=undefined; detail.value=undefined
  search.value=''; needsReview.value=false; sourceFilter.value=''; error.value=''; candidates.value.clear()
  busy.value=false; matching.value=false; rosterFailed.value=false
}
function show() { clear(); opened.value=true }
function close() { opened.value=false; clear() }
function match(row:EmployeeRow) {
  if (row.identity_issue) return row.identity_issue
  if (matching.value) return '正在核对'
  if (rosterFailed.value) return '任职未核对'
  const list=candidates.value.get(row.number) || []
  if (list.length!==1) return list.length ? '多段任职待核' : '任职待核'
  return list[0].full_name===row.name ? '工号姓名相符' : '姓名待核'
}
const matched=computed(()=>report.value?.rows.filter(row=>match(row)==='工号姓名相符').length ?? 0)
const missing=computed(()=>report.value?.rows.filter(row=>!row.number).length ?? 0)
function hasPayNote(row:EmployeeRow) {
  return Boolean(row.note_images.length || row.metrics['折算薪资']?.trim())
}
const filtered=computed(()=>{
  const word=search.value.trim()
  return (report.value?.rows??[]).filter(r=>(!needsReview.value || match(r)!=='工号姓名相符') &&
    (!comparison.value || !comparisonFilter.value || expectedStatus(r)===comparisonFilter.value) &&
    (sourceFilter.value!=='pending' || r.metrics['确认状态']!=='已确认') &&
    (sourceFilter.value!=='notes' || hasPayNote(r)) &&
    (!word || [r.number,r.name,r.department].some(v=>v.includes(word))))
})
const groups=computed(()=>[...new Set(Object.values(report.value?.metric_groups??{}))])
function metricNames(group:string) {
  return Object.entries(report.value?.metric_groups??{}).filter(([,v])=>v===group).map(([k])=>k)
}
function readFile(file:File) {
  return new Promise<string>((resolve,reject)=>{
    const reader=new FileReader()
    reader.onload=()=>resolve(String(reader.result).split(',')[1])
    reader.onerror=()=>reject(new Error('文件读取失败'))
    reader.readAsDataURL(file)
  })
}
async function parseFile(file:File,sheet?:string):Promise<FileResponse> {
  if (!/\.xlsx$/i.test(file.name) || file.size>512*1024) return {file_error:'请选择不超过 512 KiB 的 .xlsx 文件。'}
  return request<FileResponse>('/api/hr/attendance-months/file-preview/','POST',
    {workbook_data:await readFile(file),...(sheet?{sheet}:{})})
}
async function parseOther(sheet?:string) {
  const primary=report.value, file=otherFile.value, token=++otherGeneration
  comparison.value=undefined;otherError.value='';otherBusy.value=false
  if(!primary || !file)return
  otherBusy.value=true
  try {
    const result=await parseFile(file,sheet)
    if(token!==otherGeneration)return
    if('file_error' in result)otherError.value=result.file_error
    else if('sheets' in result)otherSheets.value=result.sheets
    else if(result.period!==primary.period)otherError.value='两份表的所属月份不同，请选择 '+primary.period+' 的对照表。'
    else if(![primary.format_name,result.format_name].includes('分组月度汇总') ||
            ![primary.format_name,result.format_name].includes('逐日考勤汇总'))otherError.value='请选择同月的另一种格式，逐日考勤汇总与分组月度汇总可以配对。'
    else comparison.value=result
  }catch(err){if(token===otherGeneration)otherError.value=errorMessage(err)}
  finally{if(token===otherGeneration)otherBusy.value=false}
}
function selectOther(event:Event) {
  clearOther(); otherFile.value=(event.target as HTMLInputElement).files?.[0]; void parseOther()
}
const paired=computed(()=>{
  const byNumber=new Map((comparison.value?.rows??[]).filter(r=>!r.identity_issue).map(r=>[r.number,r]))
  const matches=new Map<number,EmployeeRow>()
  for(const row of report.value?.rows??[]) {
    const other=byNumber.get(row.number)
    if(!row.identity_issue && other && other.name===row.name)matches.set(row.line,other)
  }
  return matches
})
const otherPerson=computed(()=>detail.value?paired.value.get(detail.value.line):undefined)
const otherUnpaired=computed(()=>{
  const used=new Set([...paired.value.values()].map(r=>r.line))
  return (comparison.value?.rows??[]).filter(r=>!used.has(r.line))
})
function expectedStatus(row:EmployeeRow) {
  const other=paired.value.get(row.line)
  if(!other)return '人员待核'
  const values=[row,other].map(r=>r.metrics['应出勤天数']?.trim()??'')
  if(values.some(v=>!/^\d+(\.\d+)?$/.test(v)))return '应出勤待核'
  return Number(values[0])===Number(values[1])?'应出勤相符':'应出勤有差异'
}
const differences=computed(()=>(report.value?.rows??[]).filter(r=>expectedStatus(r)==='应出勤有差异').length)
async function loadRoster(period:string, token:number) {
  matching.value=true
  try {
    const path='/api/hr/attendance-months/assignments/'
    const query=new URLSearchParams({period_month:period,page_size:'100'})
    if(props.department)query.set('workspace_department',props.department)
    const first=await request<Page<Candidate>>(path+'?'+query)
    const rows=await allPages(path,first)
    if (token!==generation) return
    const byNumber=new Map<string,Candidate[]>()
    for (const c of rows) {
      if (!c.employee_no || c.employee_no==='***') continue
      const list=byNumber.get(c.employee_no)??[]; list.push(c); byNumber.set(c.employee_no,list)
    }
    candidates.value=byNumber
  } catch { if (token===generation) rosterFailed.value=true }
  finally { if (token===generation) matching.value=false }
}
async function parse(sheet?:string) {
  const file=selected.value, token=++generation
  clearOther()
  report.value=undefined; detail.value=undefined; error.value=''; candidates.value.clear()
  matching.value=false; rosterFailed.value=false; busy.value=false; search.value=''; needsReview.value=false; sourceFilter.value=''
  if (!file) return
  busy.value=true
  try {
    const result=await parseFile(file,sheet)
    if (token!==generation) return
    if ('file_error' in result) error.value=result.file_error
    else if ('sheets' in result) sheets.value=result.sheets
    else if(props.scopeMonth && props.scopeMonth!==result.period)error.value='文件月份为 '+result.period+'，请选择 '+props.scopeMonth+' 的文件，或返回核薪工作区切换工资月。'
    else { report.value=result; void loadRoster(result.period,token) }
  } catch (err) { if (token===generation) error.value=errorMessage(err) }
  finally { if (token===generation) busy.value=false }
}
function selectFile(event:Event) {
  selected.value=(event.target as HTMLInputElement).files?.[0]; sheets.value=[]; void parse()
}
function lookup(row:EmployeeRow) {
  if (report.value && match(row)==='工号姓名相符') { emit('ledger',report.value.period,row.number); close() }
}
</script>

<template>
  <a-button type="primary" @click="show">上传出勤表</a-button>
  <a-modal :open="opened" title="出勤文件预览" :width="880" :footer="null" destroy-on-close @cancel="close">
    <div class="attendance-file">
      <label>出勤表（.xlsx）<input type="file" accept=".xlsx" @change="selectFile" /></label>
      <p>支持分组月度汇总、单行表头的逐日考勤汇总，以及含月份、姓名、工号和出勤天数的简式表。上传只生成预览，计薪由 HR 在月度出勤中确认。</p>
      <label v-if="sheets.length">选择工作表
        <select :value="report?.sheet??''" @change="parse(($event.target as HTMLSelectElement).value)">
          <option value="" disabled>请选择</option><option v-for="s in sheets" :key="s">{{s}}</option>
        </select>
      </label>
      <div v-if="busy" role="status">正在解析出勤表…</div>
      <a-alert v-if="error" type="error" role="alert" :message="error" show-icon />
      <template v-if="report">
        <h3>{{report.period}} · {{report.format_name}} · {{report.sheet}}</h3>
        <p role="status">共 {{report.rows.length}} 条人员记录，{{missing}} 条缺工号。<span v-if="matching">正在核对当月任职…</span><span v-else>工号姓名相符 {{matched}} 条，其余 {{report.rows.length-matched}} 条待人工核对。</span></p>
        <p v-if="rosterFailed">当月任职清单暂不可用，仍可核对文件中的记录。</p>
        <template v-if="report.format_name!=='简式出勤'">
          <label>同月对照表（可选）<input type="file" accept=".xlsx" @change="selectOther" /></label>
          <label v-if="otherSheets.length">对照工作表<select :value="comparison?.sheet??''" @change="parseOther(($event.target as HTMLSelectElement).value)">
            <option value="" disabled>请选择</option><option v-for="s in otherSheets" :key="s">{{s}}</option></select></label>
          <span v-if="otherBusy" role="status">正在解析对照表…</span><a-alert v-if="otherError" type="error" :message="otherError" show-icon />
          <p v-if="comparison" role="status">同月两表匹配 {{paired.size}} 人，本表待核 {{report.rows.length-paired.size}} 行，对照表待核 {{otherUnpaired.length}} 行。匹配人员中有 {{differences}} 人应出勤天数不同。逐日汇总供 HR 核对出勤和折算，分组汇总供回查打卡。</p>
          <details v-if="otherUnpaired.length"><summary>对照表待核人员</summary><ul><li v-for="r in otherUnpaired" :key="r.line">第 {{r.line}} 行 · {{r.name||'缺姓名'}} / {{r.number||'缺工号'}} · {{r.identity_issue||'本表无相同工号及姓名'}}</li></ul></details>
        </template>
        <div class="file-filters"><label>查找人员<input v-model="search" type="search" placeholder="姓名、工号或部门" /></label>
          <label><input v-model="needsReview" type="checkbox" /> 只看身份待核</label>
          <label v-if="comparison">筛选两表差异<select v-model="comparisonFilter"><option value="">全部</option>
            <option v-for="s in ['应出勤有差异','应出勤待核','人员待核','应出勤相符']" :key="s">{{s}}</option></select></label>
          <label v-if="'确认状态' in report.metric_groups || '折算薪资' in report.metric_groups">原表复核
            <select v-model="sourceFilter"><option value="">全部记录</option>
              <option v-if="'确认状态' in report.metric_groups" value="pending">原表未确认或未填写</option>
              <option v-if="'折算薪资' in report.metric_groups" value="notes">有折算文字或附图</option>
            </select>
          </label>
        </div>
        <div class="file-table" tabindex="0" aria-label="人员出勤预览">
          <table><thead><tr><th>原行</th><th>姓名 / 工号</th><th>部门</th><th>应出勤（天）</th>
            <th>{{'工作日出勤天数' in report.metric_groups?'工作日出勤':'实际出勤'}}（天）</th>
            <th v-if="'确认状态' in report.metric_groups">原表确认状态</th><th>人员核对</th><th v-if="comparison">两表核对</th><th>操作</th></tr></thead>
            <tbody><tr v-for="row in filtered" :key="row.line"><td>{{row.line}}</td><td>{{row.name||'—'}} / {{row.number||'—'}}</td>
              <td>{{row.department||'—'}}</td><td>{{row.metrics['应出勤天数']||'—'}}</td>
              <td>{{(row.metrics['工作日出勤天数']??row.metrics['实际出勤天数'])||'—'}}</td>
              <td v-if="'确认状态' in report.metric_groups">{{row.metrics['确认状态']||'未填写'}}</td>
              <td>{{match(row)}}</td><td v-if="comparison">{{expectedStatus(row)}}<span v-if="paired.has(row.line)"> · 对照表 {{paired.get(row.line)?.metrics['应出勤天数']||'—'}} 天</span></td><td><button type="button" class="file-link" @click="detail=row">查看明细</button></td></tr></tbody>
          </table>
          <p v-if="!filtered.length">没有符合条件的人员记录。</p>
        </div>
        <section v-if="detail" aria-label="出勤原表明细">
          <h3>{{detail.name||'姓名待核'}} · 原表第 {{detail.line}} 行</h3>
          <p>{{[detail.department,detail.position,detail.group,detail.employment_status].filter(Boolean).join(' · ')}}
            <span v-if="detail.hired_on && detail.hired_on!=='-'">　入职 {{detail.hired_on}}</span>
            <span v-if="detail.left_on && detail.left_on!=='-'">　离职 {{detail.left_on}}</span></p>
          <div v-for="group in groups" :key="group"><h4>{{group}}</h4>
            <dl><div v-for="label in metricNames(group)" :key="label"><dt>{{label}}</dt><dd>{{detail.metrics[label]||'—'}}</dd></div></dl>
          </div>
          <figure v-for="(note,index) in detail.note_images" :key="index" class="file-note">
            <figcaption>折算薪资附图 · {{note.cell}}</figcaption>
            <img v-if="note.image && report.images[note.image]" :src="report.images[note.image]" :alt="'原表 '+note.cell+' 折算说明'" />
            <span v-else>请打开原工作簿核对该单元格的图片。</span>
          </figure>
          <template v-if="report.dates.length">
            <h4>逐日明细</h4><div class="file-table" tabindex="0" aria-label="逐日原表明细">
              <table><thead><tr><th>日期</th><th v-for="field in report.day_fields" :key="field">{{field}}</th></tr></thead>
                <tbody><tr v-for="(day,i) in report.dates" :key="day"><td>{{day}}</td>
                  <td v-for="(value,j) in detail.days[i]" :key="j">{{value||'（空白）'}}</td></tr></tbody></table>
            </div>
          </template>
          <section v-if="comparison && otherPerson" aria-label="同月对照明细">
            <h4>{{comparison.format_name}} · 对照表第 {{otherPerson.line}} 行</h4>
            <p>应出勤 {{otherPerson.metrics['应出勤天数']||'—'}} 天<span v-if="'实际出勤天数' in otherPerson.metrics">，实际出勤 {{otherPerson.metrics['实际出勤天数']||'—'}} 天</span><span v-if="'工作日出勤天数' in otherPerson.metrics">，工作日出勤 {{otherPerson.metrics['工作日出勤天数']||'—'}} 天</span></p>
            <dl v-if="comparison.format_name==='逐日考勤汇总'"><div v-for="(value,label) in otherPerson.metrics" :key="label"><dt>{{label}}</dt><dd>{{value||'—'}}</dd></div></dl>
            <figure v-for="(note,index) in otherPerson.note_images" :key="index" class="file-note">
              <figcaption>对照表折算薪资附图 · {{note.cell}}</figcaption>
              <img v-if="note.image && comparison.images[note.image]" :src="comparison.images[note.image]" :alt="'对照表 '+note.cell+' 折算说明'" />
              <span v-else>请打开对照工作簿核对该单元格的图片。</span>
            </figure>
            <div class="file-table" tabindex="0" aria-label="对照表逐日明细"><table><thead><tr><th>日期</th><th v-for="field in comparison.day_fields" :key="field">{{field}}</th></tr></thead>
              <tbody><tr v-for="(day,i) in comparison.dates" :key="day"><td>{{day}}</td><td v-for="(v,j) in otherPerson.days[i]" :key="j">{{v||'（空白）'}}</td></tr></tbody></table></div>
          </section>
          <a-button v-if="canLookup && match(detail)==='工号姓名相符'" @click="lookup(detail)">查看此人月度出勤</a-button>
        </section>
      </template>
    </div>
  </a-modal>
</template>

<style scoped>
.attendance-file{display:grid;gap:12px;min-width:0}.attendance-file p,.attendance-file h3,.attendance-file h4{margin:0}
.attendance-file label{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.attendance-file input{max-width:100%}
.file-filters{display:flex;flex-wrap:wrap;gap:8px 20px}.file-table{max-height:18rem;overflow:auto;border:1px solid var(--line)}
.file-table table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}.file-table th,.file-table td{text-align:left;padding:6px 9px;white-space:nowrap;border-bottom:1px solid var(--line)}
.file-table thead{position:sticky;top:0;background:var(--surface,#fff)}.file-link{border:0;background:none;padding:0;color:var(--primary);cursor:pointer}
.attendance-file section{display:grid;gap:8px;min-width:0}.attendance-file dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:4px 12px;margin:4px 0 8px}
.attendance-file dl div{display:flex;gap:6px;justify-content:space-between;border-bottom:1px solid var(--line)}.attendance-file dd{margin:0;font-variant-numeric:tabular-nums}
.file-note{margin:0}.file-note img{display:block;max-width:100%;height:auto}.file-note figcaption{color:var(--muted)}
</style>
