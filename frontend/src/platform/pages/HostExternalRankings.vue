<script setup lang="ts">
import { formatDecimal } from '../../shared/decimal'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { downloadAttachment, errorMessage, request, uploadHostRanks } from '../api'
import type { Page } from '../../shared/types'

const props=defineProps<{start?:string;end?:string;projectName?:string;host?:string}>()
const base='/api/pm/host-external-ranks/'
type Ranking={employee_id:number;rank:number;value:string|null;employee_name?:string}
type Entry={id:number;project_id:number;project_name?:string;source_code:string;source_name?:string;metric:string;period_start:string;period_end:string;revision_no:number;reason?:string;filename?:string;can_open:boolean;can_download:boolean;rankings?:Ranking[]}
type Options={projects:{id:number;name:string}[];sources:{code:string;name:string}[];employee_ids?:number[];employee_count?:number}
type Preview={rows:Ranking[];revision:number;same:boolean;token:string}
const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
const dates=ref({start:today.slice(0,7)+'-01',end:today}), localProject=ref('')
const period=computed(()=>({start:props.start??dates.value.start,end:props.end??dates.value.end}))
const project=computed(()=>props.projectName??localProject.value)
const history=ref(false), rows=ref<Entry[]>([]), total=ref(0), page=ref(1), canImport=ref(false)
const listError=ref(''), loading=ref(false), notice=ref('')
const detail=ref<Entry>(), detailError=ref(''), detailOpen=ref(false)
const filteredRanks=computed(()=>{const term=(props.host||'').trim();return (detail.value?.rankings||[]).filter(row=>
  !term || String(row.employee_id)===term.replace(/^#/,'') || row.employee_name?.includes(term))})
let sequence=0, detailSequence=0, importSequence=0, memberSequence=0
async function load(n=1) {
  const ticket=++sequence
  rows.value=[];total.value=0;canImport.value=false;listError.value=''
  if(!period.value.start || !period.value.end || period.value.start>period.value.end){loading.value=false;return}
  loading.value=true
  const query=new URLSearchParams({...period.value,history:history.value?'1':'0',page:String(n),page_size:'20'})
  if(project.value.trim()) query.set('project_name',project.value.trim())
  try {
    const result=await request<Page<Entry>&{can_import:boolean}>(base+'?'+query)
    if(sequence===ticket){rows.value=result.results;total.value=result.count;page.value=n;canImport.value=result.can_import}
  }catch(err){if(sequence===ticket)listError.value=errorMessage(err)}
  finally{if(sequence===ticket)loading.value=false}
}
async function openDetail(row:Entry) {
  const ticket=++detailSequence
  detailOpen.value=true; detail.value=undefined;detailError.value=''
  try {const data=await request<Entry>(base+row.id+'/');if(ticket===detailSequence)detail.value=data}
  catch(err){if(ticket===detailSequence)detailError.value=errorMessage(err)}
}
async function download(row:Entry) {
  listError.value=''
  try {await downloadAttachment(base+row.id+'/file/','ranks','application/octet-stream')}
  catch(err){listError.value=errorMessage(err)}
}
const editing=ref(false), options=ref<Options>(), members=ref<number[]>([]), memberCount=ref(0)
const blank=()=>({project_id:'',source_code:'',metric:'',period_start:period.value.start,period_end:period.value.end,reason:''})
const draft=ref(blank()), file=ref<File>(), preview=ref<Preview>(), busy=ref(false), inputError=ref(''), replacing=ref(false)
function closeImport(){++importSequence;++memberSequence;editing.value=false;busy.value=false;preview.value=undefined;file.value=undefined}
async function begin(row?:Entry){
  closeImport()
  const ticket=++importSequence
  inputError.value='';notice.value='';options.value=undefined;members.value=[];memberCount.value=0
  replacing.value=Boolean(row)
  draft.value=row?{project_id:String(row.project_id),source_code:row.source_code,metric:row.metric,period_start:row.period_start,period_end:row.period_end,reason:''}:blank()
  editing.value=true
  try{
    const result=await request<Options>(base+'options/')
    if(ticket!==importSequence)return
    options.value=result
    if(!row){
      const match=result.projects.find(p=>p.name===project.value)
      if(match)draft.value.project_id=String(match.id)
    }
  }catch(err){if(ticket===importSequence)inputError.value=errorMessage(err)}
}
function selectFile(event:Event){file.value=(event.target as HTMLInputElement).files?.[0]}
watch([draft,file],()=>{preview.value=undefined;inputError.value=''}, {deep:true,flush:'sync'})
watch(()=>[editing.value,draft.value.project_id,draft.value.period_start,draft.value.period_end],async()=>{
  const ticket=++memberSequence
  members.value=[];memberCount.value=0
  const {project_id,period_start:start,period_end:end}=draft.value
  if(!editing.value||!project_id||!start||!end||start>end)return
  try{
    const data=await request<Options>(base+'options/?'+new URLSearchParams({project_id,start,end}))
    if(ticket===memberSequence){members.value=data.employee_ids||[];memberCount.value=data.employee_count??0}
  }catch(err){if(ticket===memberSequence)inputError.value=errorMessage(err)}
})
async function submit(step:'preview'|'confirm'){
  if(busy.value||!file.value||step==='confirm'&&!preview.value)return
  const ticket=importSequence
  const form=new FormData()
  Object.entries(draft.value).forEach(([key,value])=>form.set(key,value))
  form.set('file',file.value)
  busy.value=true;inputError.value=''
  try{
    if(step==='preview'){
      preview.value=undefined
      const result=await uploadHostRanks<Preview>(step,form)
      if(ticket===importSequence)preview.value=result
    }else{
      form.set('token',preview.value!.token)
      const result=await uploadHostRanks<{created:boolean;revision:number}>(step,form)
      if(ticket!==importSequence)return
      const saved={start:draft.value.period_start,end:draft.value.period_end}
      closeImport()
      if(!props.start)dates.value=saved
      notice.value=result.created?'已确认外部榜单 V'+result.revision:'此文件已确认，沿用 V'+result.revision
      await load()
    }
  }catch(err){if(ticket===importSequence){inputError.value=errorMessage(err);preview.value=undefined}}
  finally{if(ticket===importSequence)busy.value=false}
}
watch([period,project,history],()=>{++detailSequence;detailOpen.value=false;detail.value=undefined;notice.value='';closeImport();load()}, {immediate:true})
onBeforeUnmount(()=>{++sequence;++detailSequence;closeImport()})
</script>
<template>
  <section class="external-ranks" aria-label="主播外部排名">
    <header class="top"><div><component :is="start?'h2':'h1'">主播外部排名</component>
      <p>按数据系统文件的完整统计期间查榜。并列与缺位均保留来源名次。</p></div>
      <a-button v-if="canImport" type="primary" @click="begin()">导入外部榜单</a-button></header>
    <div class="filters">
      <template v-if="!start">
        <label>榜单开始日<input v-model="dates.start" type="date"></label><label>榜单结束日<input v-model="dates.end" type="date" :min="dates.start"></label>
        <label>品牌项目<input v-model="localProject" maxlength="128"></label>
      </template>
      <span v-else>{{period.start}} 至 {{period.end}}</span>
      <label class="check"><input v-model="history" type="checkbox">包含历史版本</label>
    </div>
    <a-alert v-if="notice" :message="notice" type="success" show-icon role="status"/>
    <a-alert v-if="listError" :message="listError" type="error" show-icon role="alert"/>
    <p v-else-if="loading" role="status">正在读取榜单…</p>
    <p v-else-if="!rows.length" role="status">所选期间暂无已确认的外部榜单。</p>
    <div v-else class="scroll"><table aria-label="外部榜单版本"><thead><tr>
      <th>品牌项目</th><th>数据来源</th><th>指标</th><th>版次</th><th>换版依据</th><th>操作</th>
    </tr></thead><tbody><tr v-for="row in rows" :key="row.id">
      <td>{{row.project_name||'#'+row.project_id}}</td><td>{{row.source_name||row.source_code}}</td><td>{{row.metric}}</td><td>V{{row.revision_no}}</td><td>{{row.reason||'—'}}</td>
      <td class="actions"><a-button v-if="row.can_open" type="link" @click="openDetail(row)">查看名次</a-button><a-button v-if="row.can_download" type="link" @click="download(row)">下载原件</a-button><a-button v-if="canImport && !history" type="link" @click="begin(row)">上传更正版</a-button></td>
    </tr></tbody></table></div>
    <a-pagination v-if="total>20" :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load"/>
    <a-modal :open="detailOpen" title="外部榜单名次" :footer="null" @cancel="detailOpen=false">
      <a-alert v-if="detailError" :message="detailError" type="error" role="alert"/>
      <template v-else-if="detail"><p>{{detail.project_name||'#'+detail.project_id}} · {{detail.source_name||detail.source_code}} · {{detail.metric}} · V{{detail.revision_no}}</p>
        <p>{{detail.period_start}} 至 {{detail.period_end}}</p>
        <div v-if="filteredRanks.length" class="scroll"><table aria-label="外部排名明细"><thead><tr><th>外部名次</th><th>员工编号</th><th v-if="filteredRanks.some(r=>r.employee_name)">姓名</th><th>指标值</th></tr></thead><tbody>
          <tr v-for="row in filteredRanks" :key="row.employee_id"><td>{{row.rank}}</td><td>#{{row.employee_id}}</td><td v-if="filteredRanks.some(r=>r.employee_name)">{{row.employee_name||'—'}}</td><td>{{formatDecimal(row.value)}}</td></tr>
        </tbody></table></div><p v-else>该主播不在这份榜单中。</p>
      </template><p v-else role="status">正在读取名次…</p>
    </a-modal>
    <a-modal :open="editing" :title="replacing?'上传外部榜单更正版':'导入外部榜单'" :footer="null" :mask-closable="!busy" :closable="!busy" :keyboard="!busy" destroy-on-close @cancel="closeImport">
      <form @submit.prevent="submit('preview')">
        <fieldset :disabled="busy" class="fields">
          <label>品牌项目<select v-model="draft.project_id" :disabled="replacing" required><option value="">选择项目</option><option v-for="p in options?.projects" :key="p.id" :value="String(p.id)">{{p.name}}</option></select></label>
          <label>数据来源<select v-model="draft.source_code" :disabled="replacing" required><option value="">选择来源</option><option v-for="s in options?.sources" :key="s.code" :value="s.code">{{s.name}}</option></select></label>
          <label>榜单开始日<input v-model="draft.period_start" type="date" :disabled="replacing || !!start" required></label>
          <label>榜单结束日<input v-model="draft.period_end" type="date" :min="draft.period_start" :disabled="replacing || !!end" required></label>
          <label class="wide">指标名称<input v-model.trim="draft.metric" maxlength="64" :readonly="replacing" required></label>
          <label class="wide">换版依据<input v-model.trim="draft.reason" maxlength="255" :required="replacing" placeholder="更正已有榜单时填写"></label>
          <label class="wide">榜单原件<input type="file" accept=".csv,.xlsx" required @change="selectFile"></label>
        </fieldset>
        <p class="help">CSV（UTF-8）或单表 XLSX，最多 500 行、1 MiB。前两列表头为“员工编号”“外部名次”，第三列可填“指标值”。</p>
        <details v-if="draft.project_id"><summary>本期可匹配主播（{{memberCount}}）</summary><p>{{members.join('、')||'暂无'}}</p><small v-if="memberCount>100">仅列出前 100 个编号。</small></details>
        <a-alert v-if="inputError" :message="inputError" type="error" role="alert"/>
        <template v-if="preview"><p role="status">{{preview.same?'与已确认文件相同':'预检通过'}} · V{{preview.revision}} · {{preview.rows.length}} 人</p>
          <div class="scroll preview"><table aria-label="榜单预检明细"><thead><tr><th>外部名次</th><th>员工编号</th><th>指标值</th></tr></thead><tbody><tr v-for="row in preview.rows" :key="row.employee_id"><td>{{row.rank}}</td><td>#{{row.employee_id}}</td><td>{{formatDecimal(row.value)}}</td></tr></tbody></table></div>
        </template>
        <footer><a-button :disabled="busy" @click="closeImport">取消</a-button>
          <a-button v-if="!preview" html-type="submit" type="primary" :loading="busy" :disabled="!file || !options">预检文件</a-button>
          <a-button v-else type="primary" :loading="busy" @click="submit('confirm')">确认导入</a-button></footer>
      </form>
    </a-modal>
  </section>
</template>
<style scoped>
.external-ranks{background:var(--surface);border:1px solid var(--line);border-radius:8px;margin-top:16px;padding:16px;min-width:0}
.top,.filters,footer{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.top h1,.top h2{margin:0}.top h2{font-size:18px}
.top p,.help{color:var(--muted);margin:6px 0}.filters{justify-content:flex-start;margin:14px 0}.filters .check{display:flex;align-items:center;gap:6px}
label{display:grid;gap:4px;min-width:0}.fields{border:0;padding:0;margin:16px 0 8px;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
input:not([type=checkbox]),select{min-height:34px;max-width:100%;padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--surface);font:inherit;color:inherit}
.wide{grid-column:1/-1}.scroll{max-width:100%;overflow:auto}.preview{max-height:200px}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;white-space:nowrap;padding:8px;border-bottom:1px solid var(--line)}th{background:var(--surface-muted,#f5f7fa)}.actions .ant-btn{padding:0 6px}
footer{justify-content:flex-end;margin-top:16px}details{margin:10px 0}details p{overflow-wrap:anywhere}
@media(max-width:550px){.fields{grid-template-columns:minmax(0,1fr)}.external-ranks{padding:12px}}
</style>
