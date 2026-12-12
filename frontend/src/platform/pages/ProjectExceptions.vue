<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 项目异常按业务月查询；入口带来的原单只在本次有权登记的来源中预选。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, errorMessage, request } from '../api'
import { onVisibleRefresh, temporaryFailure, updatedTime } from '../refresh'
import { exceptionApi, exceptionMonth, exceptionStates, sourceTypes, stateColors, type List, type Options, type Project, type SourceType, type State } from '../projectExceptions'
import ExceptionCreate from './ExceptionCreate.vue'
import ExceptionDetail from './ExceptionDetail.vue'

const route = useRoute(),router=useRouter()
const initialProject = Number(route.query.project_id) || undefined
const workspaceProject = route.query.from_month_workspace==='1' ? Number(route.query.workspace_project_id||route.query.project_id) : undefined
const workspaceMonth = route.query.from_month_workspace==='1' && typeof route.query.period_month==='string' ? route.query.period_month : undefined
const initialMonth = typeof route.query.month === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(route.query.month) ? route.query.month : ''
const initialType = typeof route.query.source_type === 'string' && Object.hasOwn(sourceTypes,route.query.source_type) ? route.query.source_type as SourceType : undefined
const initialSource = Number(route.query.source_id) || undefined
const queryStatus=route.query.status
const initialStatus=typeof queryStatus==='string' && Object.hasOwn(exceptionStates,queryStatus) ? queryStatus as State : undefined
const project = ref<number|undefined>(initialProject), month = ref(initialMonth), status = ref<State|undefined>(initialStatus)
const applied = ref({project:project.value,month:month.value,status:status.value})
const page = ref(1), pageSize = 20, result = ref<List>(), projects = ref<Project[]>([])
const busy = ref(false), error = ref(''), unavailable = ref(false), sourceNotice = ref('')
const updated=ref(''),warning=ref('')
const selected = ref<number>()
const sourceFilter = ref<{type:SourceType;id:number}>()
const form = ref<{project?:number;month:string;sourceType?:SourceType;sourceId?:number}>()
const creatable = computed(()=>projects.value.filter(p=>p.can_create))
const columnLabels={title:'异常事项',project_name:'品牌项目',month:'业务月份',status:'状态',assignee_label:'执行人',due_on:'截止日期'} as const
const columns=computed(()=>(Object.keys(columnLabels) as (keyof typeof columnLabels)[]).filter(key=>{
  const rows=result.value?.results
  return !rows?.length || rows.some(row=>Object.hasOwn(row,key) || (key==='assignee_label' && Object.hasOwn(row,'assignee_id')))
}))
function canFilter(key:string){return !result.value?.filter_fields || result.value.filter_fields.includes(key)}
let revision = 0
async function load(next=1,landing=false,quiet=false){
  const ticket=++revision
  const query=new URLSearchParams({page:String(next),page_size:String(pageSize)})
  const f=applied.value
  if(f.project) query.set('project_id',String(f.project))
  if(f.month) query.set('month',f.month)
  if(f.status) query.set('status',f.status)
  if(sourceFilter.value){query.set('source_type',sourceFilter.value.type);query.set('source_id',String(sourceFilter.value.id))}
  busy.value=true;error.value='';warning.value='';unavailable.value=false
  try {
    const [allRows,options]=await Promise.all([request<List>(exceptionApi+'?'+query),request<Options>(exceptionApi+'options/').catch(cause=>{
      if(cause instanceof ApiError && cause.status===403)return {projects:[]}
      throw cause
    })])
    if(ticket!==revision) return
    let rows=allRows
    // 原单可以关联多条独立异常。由服务端按来源筛选所有分页，避免重复登记或漏掉旧记录。
    if(landing && initialType && initialSource && initialProject && initialMonth &&
      ['source_type','source_id','project_id','month'].every(key=>allRows.filter_fields?.includes(key))){
      query.set('source_type',initialType);query.set('source_id',String(initialSource))
      rows=await request<List>(exceptionApi+'?'+query)
      if(ticket!==revision)return
      sourceFilter.value={type:initialType,id:initialSource}
    }
    result.value=rows;projects.value=options.projects;page.value=next
    updated.value=updatedTime()
    if(landing && Number(route.query.exception_id)>0){
      selected.value=Number(route.query.exception_id)
    } else if(landing && sourceFilter.value && rows.count){
      if(rows.count===1 && Number.isSafeInteger(rows.results[0]?.id))openDetail(rows.results[0].id)
    } else if(landing && initialType && initialSource){
      if(rows.capabilities.can_create && creatable.value.some(p=>p.id===initialProject)){
        form.value={project:initialProject,month:initialMonth,sourceType:initialType,sourceId:initialSource}
      } else sourceNotice.value='当前项目仅可查看异常，请由获准登记的项目成员办理。'
    }
  }catch(cause){
    if(ticket!==revision) return
    if(quiet && result.value && temporaryFailure(cause)){warning.value='更新失败，当前显示上次读取的数据。';return}
    updated.value=''
    result.value=undefined;projects.value=[];error.value=errorMessage(cause)
    unavailable.value=cause instanceof ApiError && cause.status===403
  }finally{if(ticket===revision)busy.value=false}
}
function syncLocation(id?:number){
  const f=applied.value
  void router.replace({path:route.path,query:{...(workspaceProject&&workspaceMonth?{from_month_workspace:'1',workspace_project_id:String(workspaceProject),period_month:workspaceMonth}:{}),project_id:f.project?String(f.project):undefined,
    month:f.month||undefined,status:f.status,source_type:sourceFilter.value?.type,source_id:sourceFilter.value?String(sourceFilter.value.id):undefined,
    exception_id:id?String(id):undefined}})
}
function search(){
  if(project.value!==applied.value.project || month.value!==applied.value.month)sourceFilter.value=undefined
  applied.value={project:project.value,month:month.value,status:status.value};sourceNotice.value='';syncLocation();void load()
}
function clear(){project.value=undefined;month.value='';status.value=undefined;sourceFilter.value=undefined;search()}
function create(){
  form.value={project:creatable.value.some(p=>p.id===applied.value.project)?applied.value.project:undefined,
    month:applied.value.month||exceptionMonth(),sourceType:sourceFilter.value?.type,sourceId:sourceFilter.value?.id}
}
function created(id:number,projectId:number,businessMonth:string){
  sourceFilter.value=undefined
  form.value=undefined;project.value=projectId;month.value=businessMonth;status.value=undefined
  applied.value={project:projectId,month:businessMonth,status:undefined};void load();openDetail(id)
}
function openDetail(id:number){selected.value=id;syncLocation(id)}
function closeDetail(){selected.value=undefined;syncLocation()}
function cancelCreate(){form.value=undefined;sourceFilter.value=undefined;syncLocation();void load()}
function focus(){if(!busy.value && !form.value && !selected.value)void load(page.value,false,true)}
onVisibleRefresh(focus)
onMounted(()=>{void load(1,true)})
onBeforeUnmount(()=>{++revision})
</script>
<template>
  <section class="exception-page" aria-label="项目异常">
    <router-link v-if="workspaceProject&&workspaceMonth" :to="{path:'/pm',query:{project_id:String(workspaceProject),period_month:workspaceMonth}}">返回项目月结工作台 · {{workspaceMonth}}</router-link>
    <header class="exception-heading"><h1>项目异常</h1>
      <a-space><small v-if="updated">上次更新 {{ updated }}</small><a-button :loading="busy" @click="focus">刷新</a-button></a-space>
      <a-button v-if="result?.capabilities.can_create && creatable.length" type="primary" @click="create">登记异常</a-button>
    </header>
    <form class="exception-filters data-panel" @submit.prevent="search">
      <label v-if="canFilter('project_id')">品牌项目<select v-model="project"><option :value="undefined">全部授权项目</option>
        <option v-for="p in projects" :key="p.id" :value="p.id">{{p.name}}</option></select></label>
      <label v-if="canFilter('month')">业务月份<input v-model="month" type="month"></label>
      <label v-if="canFilter('status')">异常状态<select v-model="status"><option :value="undefined">全部状态</option>
        <option v-for="(label,code) in exceptionStates" :key="code" :value="code">{{label}}</option></select></label>
      <a-space><a-button class="query-action" html-type="submit" :loading="busy">查询</a-button><a-button type="text" @click="clear">重置</a-button></a-space>
    </form>
    <a-alert v-if="sourceNotice" show-icon type="info" :message="sourceNotice"/>
    <p v-if="warning" role="status">{{warning}}</p>
    <div class="data-panel exception-list">
      <a-skeleton v-if="busy && !result" :paragraph="{rows:5}" aria-label="正在读取项目异常"/>
      <a-result v-else-if="error" :status="unavailable?'403':'warning'" :title="unavailable?'无权查看项目异常':'项目异常加载失败'" :sub-title="error">
        <template #extra><a-button @click="load(page,!!initialType)">重试</a-button></template>
      </a-result>
      <template v-else-if="result">
        <p role="status">共 {{result.count}} 条异常<span v-if="sourceFilter"> · {{sourceTypes[sourceFilter.type]}} #{{sourceFilter.id}}
          <a-button type="link" @click="sourceFilter=undefined;search()">查看本月全部异常</a-button></span></p>
        <div class="exception-table" tabindex="0" aria-label="项目异常台账，可横向滚动">
          <table><thead><tr><th v-for="col in columns" :key="col">{{columnLabels[col]}}</th><th>操作</th></tr></thead>
            <tbody><tr v-for="(row,index) in result.results" :key="row.id || index"><td v-for="col in columns" :key="col">
              <a-tag v-if="col==='status' && exceptionStates[row.status]" :color="stateColors[row.status]">{{exceptionStates[row.status]}}</a-tag>
              <template v-else>{{row[col] ?? '—'}}</template></td>
              <td><a-button v-if="Number.isSafeInteger(row.id)" type="link" @click="openDetail(row.id)">查看详情</a-button></td></tr></tbody>
          </table>
        </div>
        <a-empty v-if="!result.count" description="当前条件下没有项目异常"><a-button @click="clear">清空筛选</a-button></a-empty>
        <a-pagination v-if="result.count>pageSize" :current="page" :page-size="pageSize" :total="result.count" :show-size-changer="false" @change="load($event)"/>
      </template>
    </div>
    <ExceptionCreate v-if="form" :initial="form" :projects="creatable" @cancel="cancelCreate" @saved="created"/>
    <ExceptionDetail v-if="selected" :key="selected" :item-id="selected" @close="closeDetail" @changed="load(page)"/>
  </section>
</template>
<style scoped>
.exception-page{display:grid;gap:var(--space-4);min-width:0}.exception-heading,.exception-filters{display:flex;gap:var(--space-4);align-items:end;flex-wrap:wrap}
.exception-heading{align-items:center;justify-content:space-between}.exception-heading h1{margin:0;font-size:var(--el-font-size-extra-large)}
.data-panel{padding:var(--space-5);border:1px solid var(--line);border-radius:var(--radius-card);background:var(--surface);min-width:0}
.exception-filters label{display:grid;gap:var(--space-1);color:var(--muted);font-size:13px}
.exception-filters select,.exception-filters input{height:2.25rem;min-width:10rem;background:var(--surface);color:var(--ink);border:1px solid var(--el-border-color);border-radius:var(--radius-md);padding-inline:var(--space-2)}
.exception-table{max-height:65vh;overflow:auto}.exception-table table{width:100%;border-collapse:separate;border-spacing:0;min-width:48rem}
.exception-table th,.exception-table td{text-align:left;padding:var(--space-3);border-bottom:1px solid var(--line);background:var(--surface)}
.exception-table th{position:sticky;top:0;color:var(--muted);z-index:1;background:var(--canvas)}.exception-table th:last-child,.exception-table td:last-child{position:sticky;right:0;text-align:right;white-space:nowrap}.exception-table th:last-child{z-index:2}
.exception-table tr:hover td{background:var(--primary-soft)}.exception-table td:first-child{min-width:11rem;max-width:22rem;overflow-wrap:anywhere}
.exception-list>p{margin:0 0 var(--space-3);color:var(--muted)}.exception-list :deep(.ant-pagination){margin-top:var(--space-4);text-align:right}
@media(max-width:700px){.data-panel{padding:var(--space-3)}.exception-filters{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}.exception-filters input,.exception-filters select{min-width:0;width:100%}}
</style>
