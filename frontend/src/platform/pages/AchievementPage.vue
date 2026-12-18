<script setup lang="ts">
/** 一次查询一个业务月，项目和岗位都可单独使用；分页保留已提交的条件。 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { formatDecimal } from '../../shared/decimal'
import type { Page } from '../../shared/types'
import { allPages, errorMessage, request } from '../api'
type Option={id:number;name:string}
type Result={id:number;project_name:string;employee_name:string;roles:string;positions?:string;personal_gsv?:string|null;
  roi?:string|null;attendance?:string|null;rank?:number|string|null}
type Filters={period_month:string;project_id:string;position:string}
const monthNow=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
const defaults=():Filters=>({period_month:monthNow(),project_id:'',position:''})
const draft=ref(defaults()), applied=ref(defaults()), projects=ref<Option[]>([]), positions=ref<Option[]>([])
const canPosition=ref(false), ready=ref(false), loading=ref(false), error=ref(''), catalogError=ref('')
const canPositionName=ref(false), names=ref<string[]>([]), namesError=ref(''), namesLoading=ref(false)
const rows=ref<Result[]>([]), page=ref(1), total=ref(0)
const fields:Partial<Record<keyof Result,string>>={project_name:'品牌项目',employee_name:'员工',positions:'历史岗位',
  roles:'项目角色',personal_gsv:'已确认 GSV',roi:'投产',attendance:'出勤',rank:'主播排名'}
// 只在同名或缺少名称时显示编号，保留原选项值供接口精确筛选。
function namedOptions(options:Option[]) {
  const seen = new Set<string>(), repeated = new Set<string>()
  for (const {name} of options) {
    if (seen.has(name)) repeated.add(name)
    seen.add(name)
  }
  return options.map(({id,name})=>({id,label:!name ? '编号 '+id : repeated.has(name) ? name+'（编号 '+id+'）' : name}))
}
const projectOptions = computed(()=>namedOptions(projects.value))
const positionOptions = computed(()=>namedOptions(positions.value))
const columns=computed(()=>[
  {key:'number',title:'序号',customRender:({index}:{index:number})=>(page.value-1)*20+index+1},
  ...Object.entries(fields).filter(([key])=>rows.value.some(r=>Object.hasOwn(r,key)))
    .map(([key,title])=>({key,title,dataIndex:key,className:'field-'+key,customRender:({text}:{text:unknown})=>
      key === 'personal_gsv' || key === 'roi' ? formatDecimal(text) : text ?? '—'})),
])
const base='/api/hr/achievements/'
let version=0, catalogVersion=0, namesVersion=0
async function load(number=1) {
  const token=++version
  rows.value=[];total.value=0;error.value='';loading.value=true
  const query=new URLSearchParams({page:String(number),page_size:'20',period_month:applied.value.period_month})
  const { project_id, position } = applied.value
  if (project_id) query.set('project_id', project_id)
  if (position.startsWith('name:')) query.set('position_name', position.slice(5))
  else if (position) query.set('position_id', position)
  try {
    const result=await request<Page<Result>>(base+'?'+query)
    if(token===version){rows.value=result.results;total.value=result.count;page.value=number}
  } catch(cause) {if(token===version)error.value=errorMessage(cause)}
  finally {if(token===version)loading.value=false}
}
// 名称只取所选业务月和项目的实际任职。更换范围时，旧请求不能覆盖新候选。
async function loadNames() {
  const token = ++namesVersion
  names.value = []; namesError.value = ''; namesLoading.value = false
  if (draft.value.position.startsWith('name:')) draft.value.position = ''
  if (!canPositionName.value || !draft.value.period_month) return
  namesLoading.value = true
  try {
    const query = new URLSearchParams({period_month:draft.value.period_month, page_size:'100'})
    if (draft.value.project_id) query.set('project_id', draft.value.project_id)
    const path = base+'options/position-names/'
    const first = await request<Page<string>>(path+'?'+query)
    const items = await allPages(path, first)
    if (token === namesVersion) names.value = items
  } catch(cause) { if (token === namesVersion) namesError.value = errorMessage(cause) }
  finally { if (token === namesVersion) namesLoading.value = false }
}
watch(() => [canPositionName.value, draft.value.period_month, draft.value.project_id], loadNames, {flush:'sync'})
async function init() {
  const token=++catalogVersion
  ready.value=false;catalogError.value=''
  try {
    const first=await request<Page<Option>&{can_filter_position:boolean;can_filter_position_name:boolean}>(base+'options/projects/?page_size=100')
    const [brands,jobs]=await Promise.all([allPages(base+'options/projects/',first),
      first.can_filter_position ? allPages<Option>(base+'options/positions/') : Promise.resolve([])])
    if(token!==catalogVersion)return
    projects.value=brands;positions.value=jobs;canPosition.value=first.can_filter_position;canPositionName.value=first.can_filter_position_name;ready.value=true
    await load()
  } catch(cause) {if(token===catalogVersion)catalogError.value=errorMessage(cause)}
}
function submit(){if(draft.value.period_month){applied.value={...draft.value};void load()}}
function reset(){draft.value=defaults();submit()}
onMounted(init)
onUnmounted(()=>{++version;++catalogVersion;++namesVersion})
</script>
<template>
  <section aria-labelledby="achievement-title">
    <div class="page-heading"><h1 id="achievement-title">项目人员业绩</h1></div>
    <div class="panel">
      <p v-if="catalogError" role="alert">{{catalogError}} <a-button @click="init">重新读取</a-button></p>
      <p v-else-if="!ready" role="status">正在读取项目…</p>
      <template v-else>
        <form class="filters" aria-label="项目人员业绩筛选" @submit.prevent="submit">
          <label>业务月份<input v-model="draft.period_month" type="month" required /></label>
          <label><span id="achievement-project-label">品牌项目</span>
            <select v-model="draft.project_id" aria-labelledby="achievement-project-label"><option value="">全部项目</option>
            <option v-for="p in projectOptions" :key="p.id" :value="String(p.id)">{{p.label}}</option></select></label>
          <label v-if="canPosition || canPositionName"><span id="achievement-position-label">岗位</span>
            <select v-model="draft.position" aria-labelledby="achievement-position-label"><option value="">全部岗位</option>
              <optgroup v-if="names.length" label="当月任职名称">
                <option v-for="name in names" :key="name" :value="'name:'+name">{{name}}</option>
              </optgroup>
              <optgroup v-if="positions.length" label="岗位目录">
                <option v-for="p in positionOptions" :key="p.id" :value="String(p.id)">{{p.label}}</option>
              </optgroup>
            </select></label>
          <div class="buttons"><a-button class="query-action" type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button></div>
        </form>
        <p v-if="namesLoading" role="status">正在读取当月任职名称…</p>
        <p v-else-if="namesError" role="alert">当月任职名称读取失败。{{namesError}} <a-button @click="loadNames">重新读取岗位</a-button></p>
        <p class="basis">同项目可查看的主播按已确认 GSV 排名，同分并列并跳号。主播出勤取实际参播小时，其他人员取个人整月计薪出勤。尚无完整确认数据的指标显示为「—」。</p>
        <a-alert v-if="error" :message="error" role="alert" type="error" show-icon />
        <p v-else-if="loading" role="status">正在查询业绩…</p>
        <p v-else-if="!rows.length">所选月份和条件下暂无可查看的项目人员。</p>
        <template v-else>
          <a-table v-table-scroll="'项目人员业绩表格'" :data-source="rows" :columns="columns" :pagination="false"
            :scroll="{x:'max-content'}" :row-key="(row:Result)=>rows.indexOf(row)" />
          <a-pagination v-if="total>20" :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" />
        </template>
      </template>
    </div>
  </section>
</template>
<style scoped>
.panel{background:var(--surface);padding:16px;border:1px solid var(--line);border-radius:8px;min-width:0}
.filters,.buttons{display:flex;flex-wrap:wrap;gap:12px;align-items:end}.filters label{display:grid;gap:4px;min-width:0}
.filters input,.filters select{font:inherit;min-height:36px;max-width:100%;border:1px solid #a6b2c3;border-radius:8px;padding:4px 8px;background:var(--surface);color:inherit}
.basis{color:var(--muted);margin:12px 0}.ant-pagination{margin-top:12px}
@media(max-width:640px){.filters label{flex:1 1 9rem}.filters input,.filters select{width:100%}}
</style>
