<script setup lang="ts">
/** 四个环节按工资月分别读取授权统计，所选环节的个人明细从对应原台账加载。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, errorMessage, request } from '../api'
import { session } from '../session'
import PayrollWorkspaceRecords from './PayrollWorkspaceRecords.vue'

const stages = [
  { key:'attendance', menu:'hr.attendance_month.menu.manage', path:'/hr/attendance-months', name:'月度出勤', count:'出勤记录', pending:'待 HR 确认', action:'办理出勤', info:'上传出勤表，核对员工及出勤后确认。' },
  { key:'runs', menu:'hr.payroll_run.menu.manage', path:'/hr/payroll-runs', name:'工资核算', count:'核算记录', pending:'尚未确认实发', action:'办理工资核算', info:'按任职试算，核对应发、税额和实发。' },
  { key:'results', menu:'hr.payroll.menu.manage', path:'/hr/payroll', name:'工资结果', count:'有效实发单', pending:'', action:'查工资结果', info:'查看已确认的有效工资单和来源依据。' },
  { key:'costs', menu:'hr.employee_cost.menu.manage', path:'/hr/employee-costs', name:'人员月成本', count:'成本版本', pending:'草稿待确认', action:'核对人员成本', info:'核对已确认应发与单位社保的成本版本。' },
] as const
type Stage = typeof stages[number]
type Department = {id:number; name:string|null}
type Summary = {count:number; pending?:number; departments:Department[]}
type Card = {summary?:Summary; error?:string; denied?:boolean}
const route=useRoute(), router=useRouter()
const visible=computed(()=>stages.filter(stage=>session.menus.some(m=>m.code===stage.menu)))
const validMonth=/^(?!0000)\d{4}-(0[1-9]|1[0-2])$/
const nowMonth=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
const month=computed(()=>typeof route.query.pay_month==='string' ? route.query.pay_month : nowMonth())
const department=computed(()=>typeof route.query.pay_department==='string'?route.query.pay_department:'')
const badContext=computed(()=>!validMonth.test(month.value) || !(/^$|^[1-9]\d*$/.test(department.value)))
const cards=ref<Record<string,Card>>({}),busy=ref(false)
const choices=ref<Department[]>([])
const departmentLabel=(dept:Department)=>dept.name?dept.name+' · #'+dept.id:'部门 #'+dept.id
let version=0
let navigating:{month:string;department:string}|undefined
function selectContext(field:'pay_month'|'pay_department', value:string){
  // 路由守卫会异步刷新会话；切换第二个条件时沿用正在提交的第一个值。
  const next={...(navigating??{month:month.value,department:department.value})}
  if(field==='pay_month')next.month=validMonth.test(value)?value:nowMonth()
  else next.department=value
  navigating=next
  void router.push({path:'/hr',query:{...route.query,pay_month:next.month,pay_department:next.department||undefined}})
    .finally(()=>{if(navigating===next)navigating=undefined})
}
function destination(stage:Stage, pending=false){
  return {path:stage.path,query:{pay_month:month.value,pay_department:department.value||undefined,
    pay_state:pending?'pending_confirmation':undefined}}
}
async function refresh(){
  const seq=++version
  cards.value={}
  busy.value=false
  if(badContext.value || route.path!=='/hr')return
  busy.value=true
  const params=new URLSearchParams({period_month:month.value})
  if(department.value)params.set('workspace_department',department.value)
  const batch=await Promise.all(visible.value.map(async stage=>{
    try{return [stage.key,{summary:await request<Summary>('/api/hr/payroll-workspace/'+stage.key+'/?'+params)}] as const}
    catch(e){return [stage.key,e instanceof ApiError && e.status===403
      ? {denied:true} : {error:errorMessage(e)}] as const}
  }))
  if(seq!==version)return
  cards.value=Object.fromEntries(batch)
  // 用成功返回的授权目录替换旧目录；撤权后当前值只保留编号，不能沿用旧名称。
  const visibleDepts=new Map<number,Department>()
  for(const card of Object.values(cards.value))for(const d of card.summary?.departments||[])visibleDepts.set(d.id,d)
  choices.value=Array.from(visibleDepts.values()).sort((a,b)=>(a.name||'').localeCompare(b.name||'','zh-CN')||a.id-b.id)
  busy.value=false
}
watch(()=>[route.path,month.value,department.value,visible.value.map(s=>s.key).join(',')],()=>{choices.value=[];void refresh()},{immediate:true})
onUnmounted(()=>{++version})
</script>
<template>
  <section v-if="visible.length" class="pay-workspace" aria-labelledby="pay-workspace-heading">
    <header class="pay-head"><div><h2 id="pay-workspace-heading">部门月度核薪</h2><p>按工资所属月办理。实际发放日期及跨月调整按各自原单核对。</p></div>
      <div class="pay-scope"><label>工资月<input type="month" :value="month" @change="selectContext('pay_month',($event.target as HTMLInputElement).value)" /></label>
        <label>核薪部门<select aria-label="核薪部门" :value="department" @change="selectContext('pay_department',($event.target as HTMLSelectElement).value)">
          <option value="">全部授权部门</option><option v-if="department && !choices.some(d=>String(d.id)===department)" :value="department">部门 #{{department}}</option>
          <option v-for="d in choices" :key="d.id" :value="String(d.id)">{{departmentLabel(d)}}</option>
        </select></label></div>
    </header>
    <p v-if="badContext" role="alert">请选择有效的工资月和部门。</p>
    <div v-else class="pay-stages" :aria-busy="busy">
      <article v-for="stage in visible" :key="stage.key" :data-stage="stage.key">
        <h3>{{stage.name}}</h3>
        <div v-if="busy" class="pay-loading" aria-label="正在读取"></div>
        <template v-else-if="cards[stage.key]?.summary">
          <div class="pay-count"><strong>{{cards[stage.key].summary!.count}}</strong> {{stage.count}}</div>
          <p v-if="cards[stage.key].summary!.pending!==undefined" class="pay-pending">{{stage.pending}} {{cards[stage.key].summary!.pending}} 条</p>
          <p v-else class="pay-desc">{{stage.info}}</p>
          <div class="pay-links"><router-link :to="destination(stage)">{{stage.action}}</router-link>
            <router-link v-if="stage.key==='attendance' && (cards[stage.key].summary!.pending||0)>0" :to="destination(stage,true)">只看待确认</router-link></div>
        </template>
        <p v-else-if="cards[stage.key]?.denied" class="pay-desc">当前授权不支持按此条件汇总。<router-link :to="stage.path">查看获准台账</router-link></p>
        <p v-else-if="cards[stage.key]?.error" role="alert">{{cards[stage.key].error}} <button type="button" class="pay-retry" @click="refresh">重试</button></p>
      </article>
    </div>
    <PayrollWorkspaceRecords v-if="!badContext" :stages="visible.filter(s=>cards[s.key]?.summary)" :month="month" :department="department" :busy="busy" />
  </section>
</template>
<style scoped>
.pay-workspace { margin-bottom:var(--space-6); border:1px solid var(--line); border-radius:var(--radius-card,18px); background:var(--surface); padding:var(--space-5,20px); }
.pay-head,.pay-scope,.pay-links { display:flex; flex-wrap:wrap; gap:var(--space-3,12px); }
.pay-head { justify-content:space-between; align-items:end; }
.pay-head h2,.pay-stages h3,.pay-head p,.pay-stages p { margin:0; }
.pay-head h2 { font-size:20px; } .pay-head p,.pay-desc,.pay-pending { color:var(--muted); font-size:13px; }
.pay-head p { margin-top:4px; } .pay-scope label {display:grid;grid-template-columns:minmax(0,1fr);gap:4px;min-width:0;color:var(--muted);font-size:13px}
.pay-scope :is(input,select) {height:36px; padding:0 10px; min-width:0;max-width:100%; border:1px solid var(--control-border); border-radius:8px; background:var(--surface); color:var(--ink); font:inherit;}
.pay-stages { display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,180px),1fr)); margin-top:var(--space-5,20px);border-top:1px solid var(--line); }
.pay-stages article { padding:var(--space-4,16px) var(--space-3,12px) 0 0;display:flex; flex-direction:column; align-items:flex-start;gap:8px; }
.pay-stages h3 {font-size:16px} .pay-count {display:flex;align-items:baseline;gap:8px;color:var(--muted);font-size:13px}
.pay-count strong { font:500 28px/1 var(--number-font,Consolas,monospace);color:var(--ink) }
.pay-links {margin-top:auto} .pay-links a,.pay-retry {color:var(--primary);font-size:14px}
.pay-loading {width:6em;height:24px;background:var(--canvas);border-radius:4px} .pay-retry {border:0;background:none;cursor:pointer}
@media(max-width:600px){.pay-head{align-items:start}.pay-scope{width:100%}.pay-scope label{flex:1;min-width:0}.pay-stages{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
