<script setup lang="ts">
/** 部门月度明细直接采用原台账的分页、字段裁剪与历史归属，汇总页不另算工资。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../api'
import { display } from '../businessResources'
import { money } from '../financeAnalysis'

type StageKey = 'attendance' | 'runs' | 'results' | 'costs'
type Stage = { key:StageKey; name:string; path:string }
type RecordRow = Record<string, unknown>
const props = defineProps<{month:string; department:string; stages:Stage[]; busy:boolean}>()
const columns = {
  attendance:[['employee_name','员工'],['employee_no','工号'],['unit_code','单位'],['required_units','应出勤'],['credited_units','计薪出勤'],['status_code','状态']],
  runs:[['employee_name','员工'],['batch_code','核薪批次'],['gross_amount','应发金额'],['net_amount','实发金额'],['status_code','状态']],
  results:[['employee_name','员工'],['employee_no','工号'],['gross_amount','应发金额'],['net_amount','实发金额'],['currency_code','币种'],['confirmed_at','确认时间']],
  costs:[['employee_name','员工'],['revision_no','版本'],['cost_amount','人员月成本（元）'],['status_code','状态']],
} as const
const category = ref<StageKey>('attendance')
const active = computed(()=>props.stages.find(stage=>stage.key===category.value) ?? props.stages[0])
const result = ref<{count:number;results:RecordRow[]}>()
const pending = ref(false)
const failure = ref('')
const attempt = ref(0)
const headers = computed(()=>active.value ? columns[active.value.key].filter(([field])=>
  result.value?.results.some(row=>Object.hasOwn(row,field))) : [])
function formatCell(field:string,value:unknown) {
  if(value==='***')return '已脱敏'
  if(field.endsWith('_units') && typeof value==='string' && /^\d+\.\d+$/.test(value))return value.replace(/0+$/,'').replace(/\.$/,'')
  if(field.endsWith('_amount') && typeof value==='string')return money(value)
  return display(field,value)
}
watch(()=>[props.busy,active.value?.path,props.month,props.department,attempt.value],async (_,__,onCleanup)=>{
  // 切换月份、部门或环节后，较早请求的返回值不能覆盖当前筛选。
  let current = true
  onCleanup(()=>{current=false})
  result.value=undefined
  failure.value=''
  pending.value=false
  if(props.busy || !active.value)return
  pending.value=true
  const query=new URLSearchParams({period_month:props.month,page_size:'5'})
  if(props.department)query.set('workspace_department',props.department)
  try {
    const page=await request<{count:number;results:RecordRow[]}>('/api'+active.value.path+'/?'+query)
    if(current)result.value=page
  } catch(error) {
    if(current)failure.value=errorMessage(error)
  } finally {
    if(current)pending.value=false
  }
},{immediate:true})
</script>
<template>
  <section v-if="active || busy" class="pay-records" aria-labelledby="pay-records-title">
    <div class="records-head"><h3 id="pay-records-title">本月办理明细</h3>
      <router-link v-if="active" :to="{path:active.path,query:{pay_month:month,pay_department:department||undefined}}">
        打开{{active.name}}台账
      </router-link>
    </div>
    <div v-if="stages.length" class="records-choices" role="group" aria-label="明细类别">
      <button v-for="stage in stages" :key="stage.key" type="button" :aria-pressed="active?.key===stage.key"
        @click="category=stage.key">{{stage.name}}</button>
    </div>
    <p v-if="busy || pending" role="status">正在读取本月明细…</p>
    <p v-else-if="failure" role="alert">{{failure}} <button type="button" @click="attempt++">重试</button></p>
    <template v-else-if="result">
      <p v-if="!result.count">当前部门和工资月没有{{active?.name}}记录。</p>
      <template v-else>
        <div v-if="headers.length" class="records-scroll"><table>
          <caption>{{active?.name}} · {{month}} · 显示 {{result.results.length}} 条，共 {{result.count}} 条</caption>
          <thead><tr><th v-for="[field,label] in headers" :key="field" scope="col" :class="{numeric:field.endsWith('_amount')}">{{label}}</th></tr></thead>
          <tbody><tr v-for="(row,index) in result.results" :key="String(row.id ?? index)">
            <td v-for="[field] in headers" :key="field" :class="{numeric:field.endsWith('_amount')}">{{formatCell(field,row[field])}}</td>
          </tr></tbody>
        </table></div>
        <p v-else>共 {{result.count}} 条记录。可打开台账查看获准字段。</p>
      </template>
    </template>
  </section>
</template>
<style scoped>
.pay-records { min-width:0; border-top:1px solid var(--line); margin-top:var(--space-5,20px); padding-top:var(--space-4,16px) }
.records-head,.records-choices {display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.records-head {justify-content:space-between}.records-head h3 {margin:0;font-size:16px}
.records-head a {font-size:14px;color:var(--primary)}
.records-choices {margin:12px 0;gap:4px}
.records-choices button {background:var(--surface);border:1px solid var(--line);border-radius:6px;color:var(--muted);padding:6px 12px;cursor:pointer;font:inherit;font-size:13px}
.records-choices button[aria-pressed=true] {color:var(--primary);border-color:var(--primary);font-weight:600}
.records-scroll {overflow-x:auto}.pay-records table {border-collapse:collapse;width:100%;font-size:13px}
.pay-records caption,.pay-records p {color:var(--muted);text-align:left;font-size:13px}
.pay-records caption {padding:0 0 8px}.pay-records :is(th,td) {padding:9px 12px;text-align:left;white-space:nowrap;border-bottom:1px solid var(--line)}
.pay-records th {background:var(--canvas);font-weight:500}.pay-records .numeric {text-align:right;font-variant-numeric:tabular-nums}
</style>
