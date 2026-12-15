<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from './api'
import { money } from './financeAnalysis'
import { temporaryFailure } from './refresh'

type Snapshot = { actual:string|null; target:string|null; completion:string|null; previous:string|null; change:string|null;
  project_months:number; missing_actual:number; missing_target:number }
type Report = Snapshot & { time:{days:number;elapsed:number;percent:string}; prior_start:string; prior_end:string;
  trend:(Snapshot & {month:string})[] }
const props = defineProps<{ kind:'income'|'gsv'; filters:Record<string,string> }>()
const report=ref<Report>(), error=ref(''), denied=ref(false), loading=ref(false)
const currentMonth = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date()).slice(0,7)
const period=computed(()=>props.filters.period_month || currentMonth)
const end=computed(()=>props.filters.end_month || period.value)
const unit=computed(()=>props.kind==='income'?'最终结款':'GSV')
const heading=computed(()=>props.kind==='income'?'收入进度':'经营进度')
const percentage=(value:string|null)=>value===null?'—':formatDecimal(value)+'%'
const amount=(value:string|null)=>value===null?'待核对':money(value)+' 元'
function barWidth(value:string|null){return Math.min(100,Math.max(0,Number(value)))+'%'}
let sequence=0
async function refresh(quiet=false){
  const token=++sequence
  if (!quiet) report.value=undefined
  error.value=''
  denied.value=false
  loading.value=!report.value
  const params=new URLSearchParams({period_month:period.value,end_month:end.value})
  for(const [key,value] of Object.entries(props.filters)) if(value) params.set(key,value)
  const resource=props.kind==='income'?'revenue-board':'monthly-metrics'
  try {
    const result=await request<Report>('/api/pm/'+resource+'/progress/?'+params)
    if(token===sequence)report.value=result
  } catch(cause) {
    if(token===sequence){
      if (!temporaryFailure(cause)) report.value=undefined
      denied.value=cause instanceof ApiError && cause.status===403
      error.value=errorMessage(cause)
    }
  } finally {if(token===sequence) loading.value=false}
}
watch(()=>[props.kind,props.filters],()=>refresh(),{immediate:true,deep:true})
defineExpose({recheck:()=>refresh(true)})
onBeforeUnmount(()=>{sequence++})
</script>
<template>
  <section v-if="!denied" class="board-progress" :aria-label="heading">
    <header><h2>{{ heading }}</h2><span>{{ period }}<template v-if="end!==period"> 至 {{ end }}</template><template v-if="!filters.period_month"> · 未选月份时显示本月进度</template></span></header>
    <p v-if="loading" role="status">正在核对项目月度目标和原单…</p>
    <p v-else-if="error" role="alert">{{error}} <a-button type="link" @click="refresh(true)">重试</a-button></p>
    <template v-if="report">
      <div class="progress-cards">
        <div><h3>{{unit}}目标达成率</h3><strong>{{percentage(report.completion)}}</strong>
          <div class="track" aria-hidden="true"><i :style="{width:barWidth(report.completion)}"/></div>
          <small>实际 {{amount(report.actual)}} / 目标 {{amount(report.target)}}</small></div>
        <div><h3>自然日时间进度</h3><strong>{{percentage(report.time.percent)}}</strong>
          <div class="track" aria-hidden="true"><i :style="{width:barWidth(report.time.percent)}"/></div>
          <small>北京时间已过 {{report.time.elapsed}} 天 / 共 {{report.time.days}} 天</small></div>
        <div><h3>较上一等长期间</h3><strong>{{percentage(report.change)}}</strong>
          <small>上期 {{amount(report.previous)}} · {{report.prior_start}}<template v-if="report.prior_start!==report.prior_end"> 至 {{report.prior_end}}</template></small></div>
      </div>
      <p v-if="!report.project_months">当前期间没有可见的已确认实绩或有效目标。</p>
      <p v-else-if="report.missing_actual || report.missing_target">涉及 {{report.project_months}} 个项目月，其中 {{report.missing_actual}} 个缺实绩，{{report.missing_target}} 个缺有效正数目标。</p>
      <p v-if="report.project_months && report.change===null">本期或上期缺少可核实绩，或上期金额小于等于零，暂无法计算变化率。</p>
      <details v-if="report.trend.length>1"><summary>逐月实绩与目标</summary><div class="trend-scroll"><table>
        <thead><tr><th>月份</th><th>实际{{unit}}（元）</th><th>有效目标（元）</th><th>达成率</th></tr></thead>
        <tbody><tr v-for="row in report.trend" :key="row.month"><th>{{row.month}}</th><td>{{row.actual===null?'—':money(row.actual)}}</td><td>{{row.target===null?'—':money(row.target)}}</td><td>{{percentage(row.completion)}}</td></tr></tbody>
      </table></div></details>
    </template>
  </section>
</template>
<style scoped>
.board-progress{min-width:0;margin:var(--space-4) 0;padding:var(--space-4);border:1px solid var(--line);border-radius:var(--radius-card);background:var(--surface)}
header{display:flex;align-items:baseline;flex-wrap:wrap;gap:var(--space-3);margin-bottom:var(--space-3)}
h2,h3,p{margin:0}h2{font-size:var(--el-font-size-large)}h3{font-size:var(--el-font-size-base);font-weight:500}
header span,small,p{color:var(--muted);font-size:var(--el-font-size-small)}p,details{margin-top:var(--space-3)}
.progress-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:var(--space-3)}
.progress-cards>div{padding:var(--space-3);border-radius:var(--radius-md);background:var(--el-fill-color-light)}
strong{display:block;margin:var(--space-2) 0;font-size:var(--el-font-size-extra-large);font-variant-numeric:tabular-nums}
.track{margin-bottom:var(--space-2);height:4px;background:var(--el-border-color);border-radius:2px}.track i{display:block;height:100%;border-radius:inherit;background:var(--primary)}
summary{cursor:pointer}.trend-scroll{overflow:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{padding:var(--space-2);border-bottom:1px solid var(--line);text-align:right}th:first-child{text-align:left}
</style>
