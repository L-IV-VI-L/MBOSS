<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 财报档案以主体和真实报表期间定位，换版沿用原组，旧文件始终按原版本下载。 */
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ApiError, errorMessage, financialStatementFile, request, uploadFinancialStatement } from '../api'

type Kind = 'BALANCE'|'PROFIT'
type Row = {id:number; subject_code:string; subject_name?:string; kind:Kind; period_start:string|null; period_end:string;
  revision_no:number; status:string; remark?:string; filename?:string; withdraw_reason?:string; actions:string[]}
type Subject = {code:string; name:string; active:boolean}
type Reply = {count:number; results:Row[]; subjects:Subject[]; can_create:boolean}
const names:Record<Kind,string> = {BALANCE:'资产负债表', PROFIT:'利润表'}
const statuses:Record<string,string> = {DRAFT:'草稿', PUBLISHED:'已发布', SUPERSEDED:'历史发布版', WITHDRAWN:'已撤销'}
const endpoint='/api/finance/financial-statements/'
const filters=reactive({subject:'',kind:'',from_day:'',to_day:'',history:false})
const applied=ref<URLSearchParams>(new URLSearchParams())
const page=ref(1), data=ref<Reply>(), loading=ref(false), error=ref(''), notice=ref('')
const pageSize=20
const scope=ref<Subject[]>([]), mayUpload=ref(false)
const modal=ref<'upload'|'publish'|'withdraw'>(), current=ref<Row>()
const saving=ref(false), formError=ref(''), file=ref<File>(), reason=ref('')
const form=reactive({subject_code:'',kind:'BALANCE' as Kind,period_start:'',period_end:'',remark:''})
const activeSubjects=computed(()=>scope.value.filter(s=>s.active))
const uploadKey=ref('')
let sequence=0, downloadPending=ref<number>()
function message(e:unknown) {
  return e instanceof ApiError && e.status===400 ? '办理未通过。请核对日期、文件格式及版本是否已变更。' : errorMessage(e)
}
async function load(number=1) {
  const id=++sequence
  const params=new URLSearchParams(applied.value)
  params.set('page',String(number)); params.set('page_size',String(pageSize))
  loading.value=true; error.value=''; data.value=undefined
  try {
    const result=await request<Reply>(endpoint+'?'+params)
    if(id!==sequence)return
    data.value=result; scope.value=result.subjects; mayUpload.value=result.can_create; page.value=number
  } catch(e) {
    if(id===sequence){error.value=message(e); scope.value=[]; mayUpload.value=false}
  } finally {if(id===sequence)loading.value=false}
}
function query() {
  if(filters.from_day && filters.to_day && filters.from_day>filters.to_day){error.value='截止日范围的开始日期不能晚于结束日期。';return}
  const params=new URLSearchParams()
  for(const key of ['subject','kind','from_day','to_day'] as const)if(filters[key])params.set(key,filters[key])
  if(filters.history)params.set('history','1')
  applied.value=params; notice.value=''; void load(1)
}
function edit(action:'upload'|'withdraw'|'publish',row?:Row) {
  current.value=row; modal.value=action; file.value=undefined; reason.value=''; formError.value=''
  Object.assign(form,{subject_code:row?.subject_code||filters.subject||'', kind:row?.kind||filters.kind||'BALANCE',
    period_start:row?.period_start||'', period_end:row?.period_end||'', remark:''})
  uploadKey.value=crypto.randomUUID()
}
function changed(){uploadKey.value=crypto.randomUUID()}
function changeFile(e:Event){file.value=(e.target as HTMLInputElement).files?.[0];changed()}
function close(){if(!saving.value)modal.value=undefined}
async function save() {
  if(saving.value||!modal.value)return
  formError.value=''
  if(modal.value==='upload'){
    if(!form.subject_code || !form.period_end || (form.kind==='PROFIT' && !form.period_start) || !file.value){
      formError.value='请选择主体、完整期间及财报文件。';return
    }
    if((form.kind==='PROFIT' && form.period_start>form.period_end) || (current.value && !form.remark.trim())){
      formError.value='请核对报表期间，并填写换版说明。';return
    }
    if(file.value.size===0 || file.value.size>10*1024*1024 || !/\.(pdf|xlsx)$/i.test(file.value.name)){
      formError.value='请选择 10 MiB 以内的 PDF 或 XLSX 文件。';return
    }
  }
  if(modal.value==='withdraw' && !reason.value.trim()){formError.value='请填写撤销原因。';return}
  saving.value=true
  try{
    if(modal.value==='upload'){
      const body=new FormData()
      for(const k of ['subject_code','kind','period_end','remark'] as const)body.set(k,form[k])
      if(form.kind==='PROFIT')body.set('period_start',form.period_start)
      body.set('expected_revision',String(current.value?.revision_no||0));body.set('file',file.value!)
      await uploadFinancialStatement(body,uploadKey.value)
      Object.assign(filters,{subject:form.subject_code,kind:form.kind,from_day:'',to_day:'',history:false})
      query();notice.value='财报已存为草稿。'
    }else if(current.value){
      await request(endpoint+current.value.id+'/'+modal.value+'/','POST',modal.value==='withdraw'?{reason:reason.value.trim()}:{})
      notice.value=modal.value==='withdraw'?'此版本已撤销。':'此版本已发布。';void load(page.value)
    }
    modal.value=undefined
  }catch(e){formError.value=message(e)}finally{saving.value=false}
}
async function download(row:Row){
  if(downloadPending.value)return
  downloadPending.value=row.id; error.value=''
  try{
    const response=await financialStatementFile(row.id)
    const blob=await response.blob(),href=URL.createObjectURL(blob),a=document.createElement('a')
    const disposition=response.headers.get('Content-Disposition')||''
    const encoded=disposition.match(/filename\*=utf-8''([^;]+)/i),quoted=disposition.match(/filename="([^"]+)"/i)
    a.download=encoded?decodeURIComponent(encoded[1]):quoted?.[1]||'statement.'+(blob.type==='application/pdf'?'pdf':'xlsx')
    a.href=href; a.click(); window.setTimeout(()=>URL.revokeObjectURL(href),1000)
  }catch(e){error.value=message(e)}finally{downloadPending.value=undefined}
}
onMounted(()=>load())
onUnmounted(()=>{sequence++})
</script>
<template>
  <div class="statements"><header class="page-heading"><h1>财务报表归档</h1>
    <a-button v-if="mayUpload" type="primary" @click="edit('upload')">上传财报</a-button></header>
    <form class="filters panel" @submit.prevent="query">
      <label>财务主体<select v-model="filters.subject"><option value="">全部主体</option>
        <option v-for="s in scope" :key="s.code" :value="s.code">{{s.name}}</option></select></label>
      <label>报表种类<select v-model="filters.kind"><option value="">全部种类</option>
        <option v-for="(name,key) in names" :key="key" :value="key">{{name}}</option></select></label>
      <label>截止日从<input v-model="filters.from_day" type="date"></label>
      <label>截止日至<input v-model="filters.to_day" type="date"></label>
      <label class="history"><input v-model="filters.history" type="checkbox">包含历史版本</label>
      <a-button class="query-action" html-type="submit">查询</a-button>
    </form>
    <p v-if="notice" role="status">{{notice}}</p>
    <a-alert v-if="error" type="error" :message="error" show-icon><template #action><a-button @click="load(page)">重试</a-button></template></a-alert>
    <section class="panel records" aria-label="财报档案">
      <a-skeleton v-if="loading" active :paragraph="{rows:3}"/>
      <a-empty v-else-if="data && !data.count" description="所选范围暂无财报"/>
      <template v-else-if="data">
        <div class="scroll"><table><caption>财报档案 · 共 {{data.count}} 条</caption>
          <thead><tr><th>财务主体</th><th>报表与期间</th><th>版本</th><th>状态</th><th>原件与说明</th><th>办理</th></tr></thead>
          <tbody><tr v-for="row in data.results" :key="row.id">
            <td>{{row.subject_name||row.subject_code}}</td><td>{{names[row.kind]}}<small>{{row.period_start?row.period_start+' 至 ': '截至 '}}{{row.period_end}}</small></td>
            <td>第 {{row.revision_no}} 版</td><td>{{statuses[row.status]}}</td><td>{{row.filename}}<small>{{row.remark}}</small>
              <small v-if="row.withdraw_reason">撤销原因 {{row.withdraw_reason}}</small></td>
            <td><div class="actions">
              <a-button v-if="row.actions.includes('download')" size="small" :loading="downloadPending===row.id" @click="download(row)">下载原件</a-button>
              <a-button v-if="row.actions.includes('publish')" size="small" @click="edit('publish',row)">发布</a-button>
              <a-button v-if="row.actions.includes('revise') && activeSubjects.some(s=>s.code===row.subject_code)" size="small" @click="edit('upload',row)">上传新版</a-button>
              <a-button v-if="row.actions.includes('withdraw')" size="small" @click="edit('withdraw',row)">撤销</a-button>
            </div></td></tr></tbody></table></div>
        <a-pagination v-if="data.count>pageSize" :current="page" :page-size="pageSize" :total="data.count" :show-size-changer="false" @change="load"/>
      </template>
    </section>
    <a-modal :open="!!modal" :title="modal==='upload'?(current?'上传新版财报':'上传财报'):modal==='publish'?'发布该版财报':'撤销该版财报'"
      :confirm-loading="saving" :closable="!saving" :mask-closable="!saving" :keyboard="!saving" :cancel-button-props="{disabled:saving}"
      :ok-button-props="{danger:modal==='withdraw'}" :ok-text="modal==='upload'?'保存草稿':modal==='publish'?'确认发布':'确认撤销'" @ok="save" @cancel="close">
      <form v-if="modal==='upload'" class="upload" @input="changed" @submit.prevent="save">
        <label>财务主体<select v-model="form.subject_code" aria-label="财务主体" required :disabled="!!current"><option value="">请选择主体</option>
          <option v-for="s in activeSubjects" :key="s.code" :value="s.code">{{s.name}}</option></select></label>
        <p v-if="!activeSubjects.length">请由管理员在“财务报表主体”字典中登记主体后上传。</p>
        <label>报表种类<select v-model="form.kind" aria-label="报表种类" :disabled="!!current"><option v-for="(name,key) in names" :key="key" :value="key">{{name}}</option></select></label>
        <label v-if="form.kind==='PROFIT'">起始日<input v-model="form.period_start" type="date" required :disabled="!!current"></label>
        <label>截止日<input v-model="form.period_end" type="date" required :disabled="!!current"></label>
        <label>财报原件<input type="file" accept=".pdf,.xlsx" required @change="changeFile"></label>
        <label>{{current?'换版说明':'版本说明（选填）'}}<input v-model="form.remark" maxlength="255" :required="!!current"></label>
      </form>
      <template v-else-if="current"><p>{{current.subject_name||current.subject_code}} · {{names[current.kind]}} · {{current.period_end}} · 第 {{current.revision_no}} 版</p>
        <p v-if="modal==='publish'">发布后，此版本用于当前期间查询。</p>
        <label v-else class="upload">撤销原因<input v-model="reason" maxlength="255" required><small>撤销后保留归档记录并关闭此版本下载。</small></label>
      </template>
      <p v-if="formError" role="alert">{{formError}}</p>
    </a-modal>
  </div>
</template>
<style scoped>
.statements,.upload,.filters label{display:grid;gap:var(--space-3)}.statements{min-width:0}
.filters,.actions{display:flex;align-items:end;gap:var(--space-3);flex-wrap:wrap}.filters,.records{padding:var(--space-4);min-width:0}
.filters label,.upload label{gap:var(--space-1);color:var(--muted);font-size:var(--el-font-size-small)}.upload label{display:grid}
.filters .history{display:flex;align-items:center;align-self:center}.filters :is(input,select),.upload :is(input,select){max-width:100%;min-width:0;padding:var(--space-2);border:1px solid var(--line);border-radius:var(--radius-md);background:var(--surface);color:var(--ink);font:inherit}
.scroll{overflow:auto}.records table{width:100%;border-collapse:collapse}.records caption{text-align:left;padding:var(--space-2);color:var(--muted)}
.records th,.records td{text-align:left;padding:var(--space-3);border-bottom:1px solid var(--line)}.records th{background:var(--canvas);white-space:nowrap}.records small{display:block;color:var(--muted);overflow-wrap:anywhere}.records .actions{gap:var(--space-1)}
</style>
