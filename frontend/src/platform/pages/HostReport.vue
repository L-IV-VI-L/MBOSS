<script setup lang="ts">
import { formatDecimal } from '../../shared/decimal'
/** 按已提交的业务日期和目录条件翻页，撤权或查询失败时清空上次的结果。 */
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import type { Page } from '../../shared/types'
import { errorMessage, request } from '../api'
import { session } from '../session'
import HostWorkReview, { type WorkReview } from '../HostWorkReview.vue'
import HostExternalRankings from './HostExternalRankings.vue'

type OptionalField = 'employee_name'|'department_name'|'project_name'|'employment_type'|'employment_group'
type Row = {employee_id:number; employee_name?:string; department_name?:string; project_name?:string; employment_type?:string;
  live_hours:string; segment_count?:number; coverage?:string; hourly_rank?:number|null; personal_gmv?:string|null;
  hourly_gmv?:string|null; employment_group?:string; work_type_evidence?:WorkReview[]}
function defaults() {
  const today = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
  return {start_date:today.slice(0,7)+'-01', end_date:today, host:'', department_name:'', project_name:'', employment_type:'',employment_group:'',order:'employee'}
}
const draft=ref(defaults()), applied=ref(defaults()), rows=ref<Row[]>([]), available=ref<OptionalField[]>([])
const page=ref(1), total=ref(0), loading=ref(false), error=ref('')
const canRank=ref(false)
const moreFilters=ref(false), expandedHost=ref<number>()
const types={REGULAR:'正式员工', PROBATION:'试用期', INTERN:'实习生', PART_TIME:'兼职'}
const coverage:Record<string,string>={COMPLETE:'归因完整',INCOMPLETE:'缺少有效归因',OVERLAP:'时段重叠'}
const labels={hourly_rank:'名次',employee_id:'员工编号', employee_name:'主播姓名', hourly_gmv:'小时均成交（元）',personal_gmv:'个人成交（元）',
  live_hours:'实播总时长（小时）',coverage:'成交依据',department_name:'项目所属部门', project_name:'项目',
  employment_type:'业务日用工类型',employment_group:'用工归类',segment_count:'参与段数'}
const columns=computed(()=>Object.entries(labels).filter(([key])=>rows.value.some(r=>Object.hasOwn(r,key)))
  .map(([key,title])=>({key,title,dataIndex:key,className:'field-'+key,align:['hourly_gmv','personal_gmv','live_hours','segment_count','hourly_rank'].includes(key)?'right' as const:'left' as const})))
function cellValue(key:string, value:unknown) {
  return ['hourly_gmv','personal_gmv','live_hours'].includes(key) ? formatDecimal(value) : value ?? '—'
}
let version=0
async function load(number=1) {
  const token=++version
  expandedHost.value=undefined
  loading.value=true; error.value=''; rows.value=[]; total.value=0
  const {host,...filters}=applied.value
  const query=new URLSearchParams({page:String(number),page_size:'20'})
  for(const [key,value] of Object.entries(filters)) if(value) query.set(key,value)
  if(host) {
    if(host.startsWith('#') || !available.value.includes('employee_name')) query.set('employee_id',host.replace(/^#/,''))
    else query.set('employee_name',host)
  }
  try {
    const result=await request<Page<Row>&{filter_fields:OptionalField[];can_rank:boolean}>('/api/pm/host-report/?'+query)
    if(token===version) {rows.value=result.results; total.value=result.count; page.value=number; available.value=result.filter_fields;canRank.value=result.can_rank}
  } catch(reason) {if(token===version) error.value=errorMessage(reason)}
  finally {if(token===version) loading.value=false}
}
function submit() {applied.value={...draft.value,host:draft.value.host.trim()}; load()}
function reset() {draft.value=defaults(); submit()}
onMounted(()=>load())
onBeforeUnmount(()=>{++version})
</script>
<template>
  <section aria-labelledby="host-report-title" class="host-report">
    <div class="page-heading"><h1 id="host-report-title">主播数据查询</h1></div>
    <div class="panel">
      <form aria-label="主播时长筛选" :class="{'more-filters':moreFilters}" @submit.prevent="submit">
        <label>开始业务日<input v-model="draft.start_date" type="date" required /></label>
        <label>结束业务日<input v-model="draft.end_date" type="date" :min="draft.start_date" required /></label>
        <label>主播<input v-model="draft.host" :placeholder="available.includes('employee_name')?'姓名或 #员工编号':'员工编号'" maxlength="65" /></label>
        <label v-if="available.includes('department_name')" class="advanced">项目所属部门<input v-model.trim="draft.department_name" maxlength="64" /></label>
        <label v-if="available.includes('project_name')" class="advanced">项目名称<input v-model.trim="draft.project_name" maxlength="128" /></label>
        <label v-if="available.includes('employment_type')" class="advanced">用工类型<select v-model="draft.employment_type">
          <option value="">全部类型</option><option v-for="(name,code) in types" :key="code" :value="code">{{name}}</option>
        </select></label>
        <label v-if="available.includes('employment_group')" class="advanced">用工归类<select v-model="draft.employment_group">
          <option value="">全部归类</option><option value="FULL_TIME">全职</option><option value="PART_TIME">兼职</option><option value="PENDING">待核验</option>
        </select></label>
        <label v-if="canRank">统计方式<select v-model="draft.order"><option value="employee">实播时长明细</option><option value="hourly_gmv">小时均成交排名</option></select></label>
        <div class="buttons"><a-button class="query-action" type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button>
          <a-button v-if="available.some(f=>f!=='employee_name')" class="mobile-filters" :aria-expanded="moreFilters" @click="moreFilters=!moreFilters">{{moreFilters?'收起筛选':'更多筛选'}}{{[draft.department_name,draft.project_name,draft.employment_type,draft.employment_group].filter(Boolean).length || ''}}</a-button></div>
      </form>
      <details v-if="applied.order==='hourly_gmv'" class="basis"><summary>排名计算说明</summary>小时均成交 = 已确认个人 GMV ÷ 精确实播小时。归因覆盖全部参播时段且无重叠时入榜，相同金额并列。搜索姓名或员工编号保留榜内名次。</details>
      <p v-else class="basis">按开播业务日查询已确认的主播参与段。同一主播同时参与多段直播，重叠时间只计一次。</p>
      <a-alert v-if="error" :message="error" role="alert" type="error" show-icon />
      <p v-else-if="loading" role="status">正在查询实播时长…</p>
      <p v-else-if="!rows.length" role="status">所选期间和条件下没有可查看的已确认主播参与段。</p>
      <template v-else>
        <table v-if="applied.order==='hourly_gmv'" aria-label="手机主播小时均成交排名" class="compact-ranks"><thead><tr><th>名次</th><th>主播</th><th>小时均成交<br>元/小时</th></tr></thead>
          <tbody><template v-for="row in rows" :key="row.employee_id"><tr>
            <td>{{row.hourly_rank??'—'}}</td><td><button type="button" :aria-expanded="expandedHost===row.employee_id" @click="expandedHost=expandedHost===row.employee_id?undefined:row.employee_id">{{row.employee_name||('#'+row.employee_id)}}</button>
              <small v-if="row.employee_name">#{{row.employee_id}}</small></td>
            <td>{{formatDecimal(row.hourly_gmv)}}</td></tr>
            <tr v-if="expandedHost===row.employee_id"><td colspan="3"><dl>
              <template v-for="c in columns.filter(c=>!['hourly_rank','employee_id','employee_name','hourly_gmv'].includes(c.key))" :key="c.key">
                <dt>{{c.title}}</dt><dd>{{c.key==='coverage'?(coverage[row.coverage||'']||'—'):cellValue(c.key,row[c.key as keyof Row])}}
                  <HostWorkReview v-if="c.key==='employment_group' && row.work_type_evidence?.length" :name="row.employee_name||('#'+row.employee_id)" :items="row.work_type_evidence" @saved="load(1)"/></dd></template>
            </dl></td></tr></template></tbody></table>
        <a-table :class="{'wide-ranks':applied.order==='hourly_gmv'}" v-table-scroll="'主播时长表格'" :columns="columns" :data-source="rows" :pagination="false"
          :scroll="{x:'max-content'}" row-key="employee_id">
          <template #bodyCell="{column,record,text}">
            <span v-if="column.key==='coverage'" class="ledger-cell"
              :data-tone="text==='COMPLETE'?'positive':text==='OVERLAP'?'danger':text==='INCOMPLETE'?'pending':undefined">{{coverage[text]||text}}</span>
            <template v-else-if="column.key==='employment_group'">{{text}} <HostWorkReview v-if="record.work_type_evidence?.length" :name="record.employee_name||('#'+record.employee_id)" :items="record.work_type_evidence" @saved="load(1)"/></template>
            <template v-else>{{cellValue(column.key,text)}}</template>
          </template>
        </a-table>
        <a-pagination v-if="total>20" :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" />
      </template>
    </div>
    <HostExternalRankings v-if="session.menus.some(entry=>entry.code==='pm.host_external_rank.menu.manage')"
      :start="applied.start_date" :end="applied.end_date" :project-name="applied.project_name" :host="applied.host"/>
  </section>
</template>
<style scoped>
.panel{min-width:0;padding:16px;border:1px solid var(--line);border-radius:8px;background:var(--surface)}
form,.buttons{display:flex;flex-wrap:wrap;align-items:end;gap:12px}label{display:grid;gap:4px;min-width:0}
input,select{font:inherit;color:inherit;background:var(--surface);border:1px solid #a6b2c3;border-radius:8px;padding:5px 8px;min-height:36px;max-width:100%;width:10.5rem}
.basis{color:var(--muted);margin:14px 0}.ant-pagination{margin-top:12px}.panel :deep(td){font-variant-numeric:tabular-nums}
.mobile-filters,.compact-ranks{display:none}.basis summary{cursor:pointer;width:fit-content}
@media(max-width:640px){
  label{flex:1 1 9rem}input,select{width:100%}.advanced,.wide-ranks{display:none}.more-filters .advanced{display:grid}
  .mobile-filters{display:inline-block}.compact-ranks{display:table;width:100%;border-collapse:collapse}
  .compact-ranks th,.compact-ranks td{padding:var(--space-2);border-bottom:1px solid var(--line);text-align:left}
  .compact-ranks th{color:var(--muted);font-weight:var(--fw-medium);background:var(--el-table-header-bg-color)}
  .compact-ranks td:last-child,.compact-ranks th:last-child{text-align:right;font-variant-numeric:tabular-nums}
  .compact-ranks button{padding:0;border:0;background:transparent;color:var(--primary);text-align:left;cursor:pointer}
  .compact-ranks small{display:block;color:var(--muted)}.compact-ranks dl{display:grid;grid-template-columns:auto 1fr;gap:var(--space-2);text-align:left}
  .compact-ranks dd{margin:0;text-align:right}
}
</style>
