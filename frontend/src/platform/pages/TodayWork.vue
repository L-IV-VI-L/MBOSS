<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 首页按当前菜单请求相应原单，列表翻页和刷新保留原内容。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../api'
import { session } from '../session'
import { formatDateTime } from '../../shared/dateTime'

type Kind = 'exception' | 'shift' | 'target'
type Item = {kind:Kind;id:number;project_id:number;project_name?:string;title:string;state:string;
  owner?:string;due?:string;source_at?:string;ended_at?:string;can_fill?:boolean}
type Result = {count:number;results:Item[];as_of:string}
const menus = computed(()=>new Set(session.menus.map(m=>m.code)))
const required = {exception:'pm.project_exception.menu.manage',shift:'pm.shift.menu.manage',target:'pm.month_metric.menu.manage'}
const kinds = computed(()=>(Object.keys(required) as Kind[]).filter(kind=>menus.value.has(required[kind])).join(','))
const labels = {exception:'项目异常',shift:'未回填场次',target:'目标偏差'}
const kind = ref<Kind|''>('')
const report = ref<Result>(), busy = ref(false), error = ref(''), page = ref(1)
const size = 8
let version = 0
function destination(item:Item){
  if(item.kind==='exception') return {path:'/pm/project-exceptions',query:{exception_id:String(item.id)}}
  if(item.kind==='target') return {path:'/pm/monthly-metrics',query:{view_metric:String(item.id)}}
  if(item.can_fill && menus.value.has('pm.live_session.menu.manage'))
    return {path:'/pm/live-sessions',query:{fill_shift:String(item.id)}}
  return {path:'/pm/shifts',query:{view_shift:String(item.id)}}
}
function action(item:Item){
  if(item.kind==='target') return '核对经营月报'
  if(item.kind==='shift') return destination(item).path==='/pm/live-sessions' ? '登记实播' : '查看班次'
  return '打开异常单'
}
async function load(next=page.value){
  const ticket=++version
  if(!kinds.value){report.value=undefined;busy.value=false;return}
  busy.value=true;error.value=''
  const params=new URLSearchParams({sources:kind.value || kinds.value,page:String(next),page_size:String(size)})
  try{
    const data=await request<Result>('/api/pm/today-work/?'+params)
    if(ticket===version){report.value=data;page.value=next}
  }catch(reason){
    if(ticket!==version)return
    if(reason instanceof ApiError && (reason.status===401 || reason.status===403)){report.value=undefined}
    if(reason instanceof ApiError && reason.status===404 && next>1){void load(1);return}
    error.value=errorMessage(reason)
  }finally{if(ticket===version)busy.value=false}
}
// 岗位或账号切换时丢弃旧快照，避免残留授权范围之外的待办。
watch([kinds,()=>session.user?.id],()=>{kind.value='';report.value=undefined;void load(1)})
function recheck(){if(!document.hidden && !busy.value)void load()}
onMounted(()=>{void load(1);window.addEventListener('focus',recheck);window.addEventListener('online',recheck)})
onBeforeUnmount(()=>{++version;window.removeEventListener('focus',recheck);window.removeEventListener('online',recheck)})
</script>
<template>
  <section v-if="kinds" class="panel today-work" aria-label="今日需处理">
    <header><div><h2>{{kinds==='shift'?'未回填场次':'今日需处理'}}</h2><p v-if="report">截至 {{formatDateTime(report.as_of)}} · {{report.count}} 项</p></div>
      <div class="today-controls"><label>事项类型<select v-model="kind" @change="load(1)">
        <option value="">全部事项</option><template v-for="(label,key) in labels" :key="key">
          <option v-if="menus.has(required[key])" :value="key">{{label}}</option></template>
      </select></label><a-button :loading="busy" @click="load()">刷新待办</a-button></div>
    </header>
    <a-alert v-if="error" :message="error" type="warning" show-icon/>
    <a-skeleton v-if="busy && !report" active :paragraph="{rows:2}" aria-label="正在读取待办"/>
    <div v-else-if="report?.count" class="today-list">
      <article v-for="item in report.results" :key="item.kind+item.id">
        <div class="task-brand">{{item.project_name || '项目 #'+item.project_id}}</div>
        <div class="task-main"><strong>{{item.title}}</strong><small>{{item.owner || '责任人待核对'}}
          <template v-if="item.due"> · 执行期限 {{item.due}}</template>
          <template v-if="item.source_at"> · 最近{{item.kind==='target'?'填报':'办理'}} {{formatDateTime(item.source_at)}}</template>
          <template v-if="item.ended_at"> · 计划下播 {{formatDateTime(item.ended_at)}}</template>
        </small></div>
        <a-tag :color="item.state==='已逾期'?'red':['今日到期','明日到期','目标偏差'].includes(item.state)?'orange':'blue'">{{item.state}}</a-tag>
        <router-link :to="destination(item)">{{action(item)}}</router-link>
      </article>
      <a-pagination v-if="report.count>size" :current="page" :total="report.count" :page-size="size" :show-size-changer="false" @change="load"/>
    </div>
    <p v-else-if="report" class="today-empty" role="status">{{kinds==='shift'?'当前没有需要回填的场次。':'当前没有需要你跟进的事项。'}}</p>
  </section>
</template>
<style scoped>
.today-work{padding:var(--space-4);margin-bottom:var(--space-4);min-width:0}
header,.today-controls,label{display:flex;gap:var(--space-2);align-items:center;flex-wrap:wrap}
header{justify-content:space-between;gap:var(--space-3)}h2,p{margin:0}h2{font-size:var(--el-font-size-large)}
header p,.task-main small,.today-empty,label{color:var(--muted);font-size:var(--el-font-size-small)}
select{border:1px solid var(--line);border-radius:var(--radius-md);padding:var(--space-1) var(--space-2);color:var(--ink);background:var(--surface);min-height:2rem}
.today-list,.today-empty,.ant-alert{margin-top:var(--space-3)}article{display:grid;grid-template-columns:minmax(6rem,1fr) minmax(12rem,3fr) auto auto;
  gap:var(--space-3);align-items:center;padding:var(--space-3) 0;border-top:1px solid var(--line)}
.task-main{display:grid;gap:var(--space-1)}.task-brand,.task-main{overflow-wrap:anywhere}
article .ant-tag{margin:0;width:fit-content}.ant-pagination{margin-top:var(--space-3);text-align:right}
@media(max-width:700px){article{grid-template-columns:1fr auto;gap:var(--space-2)}.task-main{grid-column:1/-1;grid-row:2}
article .ant-tag{grid-column:2;grid-row:1}article a{grid-column:1/-1;width:fit-content}}
</style>
