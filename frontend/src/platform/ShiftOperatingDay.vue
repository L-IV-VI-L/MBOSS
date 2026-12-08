<script setup lang="ts">
/** 只呈现接口返回的班次和指标。全天比值由后端用同一组金额重新计算。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { request, errorMessage } from './api'
import { formatDateTime } from '../shared/dateTime'
import { exceptionMenu, sourceRoute } from './projectExceptions'
import { session } from './session'
type Values={seconds:string|null;gmv?:string|null;ad_spend?:string|null;roi?:string|null;hourly_gmv?:string|null}
type Crew={full_name?:string;host_id?:number;second_host_id?:number;control_id?:number}
type ShiftRow=Values & {shift_id:number;shift_code:string;state:string;actual_start_at:string|null;actual_end_at:string|null;crew:Crew[]}
type Report={business_date:string; project_id?:number; project_room_id:number; room_name?:string; results:ShiftRow[]; day_total:Values|null}
const props=defineProps<{shiftId:number;hideExceptionLink?:boolean}>()
defineEmits<{close:[]}>()
const data=ref<Report>(),error=ref(''),loading=ref(false)
let revision=0
async function load(){
  const token=++revision
  loading.value=true;error.value='';data.value=undefined
  try{
    const result=await request<Report>('/api/pm/shifts/'+props.shiftId+'/operating-day/')
    if(revision===token)data.value=result
  }catch(err){if(revision===token)error.value=errorMessage(err)}
  finally{if(revision===token)loading.value=false}
}
const columns=[['gmv','成交金额（元）'],['ad_spend','投放金额（元）'],['roi','ROI'],['hourly_gmv','小时均成交（元）'],['seconds','实播时长']] as const
const shown=computed(()=>columns.filter(([key])=>data.value?.results.some(row=>key in row)))
function value(row:Values,key:keyof Values){
  if(!(key in row))return '—'
  const raw=row[key]
  if(raw==null)return key==='roi' && Number(row.ad_spend)===0 && row.ad_spend!=null?'不可计算':'待核对'
  if(key==='seconds'){
    const seconds=Number(raw)
    return Math.floor(seconds/3600)+'小时 '+Math.floor(seconds%3600/60)+'分 '+Math.floor(seconds%60)+'秒'
  }
  return key==='roi'||key==='hourly_gmv'?raw:raw.replace(/(\.\d*?[1-9])0+$|\.0+$/, '$1')
}
function crew(p:Crew){
  const role=p.control_id?'场控':'主播'
  return role+' '+(p.full_name??'员工 #'+(p.host_id??p.second_host_id??p.control_id))
}
onMounted(load)
onBeforeUnmount(()=>{++revision})
</script>
<template>
  <a-drawer open title="班次经营日报" :width="'min(800px,100vw)'" @close="$emit('close')">
    <p v-if="loading" role="status">正在读取已确认经营数据…</p>
    <a-alert v-else-if="error" role="alert" type="error" :message="error"><template #action><a-button size="small" @click="load">重试</a-button></template></a-alert>
    <template v-else-if="data">
      <h2>{{data.business_date}}</h2>
      <p>{{data.room_name ?? ('项目直播间 #'+data.project_room_id)}}</p>
      <section v-if="data.day_total" aria-label="全天合计">
        <h3>全天合计</h3>
        <dl><template v-for="[key,label] in shown" :key="key"><div v-if="key in data.day_total"><dt>{{label}}</dt><dd>{{value(data.day_total,key)}}</dd></div></template></dl>
      </section>
      <section v-for="row in data.results" :key="row.shift_id" :data-shift-id="row.shift_id" :aria-label="row.shift_code+' 班'">
        <header><h3>{{row.shift_code}} 班</h3><span>{{row.state}}</span></header>
        <p v-if="row.crew.length">排班人员　{{row.crew.map(crew).join('、')}}</p>
        <p v-if="row.actual_start_at">实播 {{formatDateTime(row.actual_start_at)}} 至 {{row.actual_end_at?formatDateTime(row.actual_end_at):'待核对'}}</p>
        <dl><div v-for="[key,label] in shown" :key="key"><dt>{{label}}</dt><dd>{{value(row,key)}}</dd></div></dl>
        <router-link v-if="!hideExceptionLink && data.project_id && session.menus.some(item=>item.code===exceptionMenu)"
          :to="sourceRoute(data.project_id,data.business_date.slice(0,7),'SHIFT',row.shift_id)">跟进项目异常</router-link>
      </section>
    </template>
  </a-drawer>
</template>
<style scoped>
section{padding:14px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
h2,h3,p,dl,dd{margin:0}p{margin:6px 0 12px;color:var(--muted)}
header{display:flex;align-items:center;justify-content:space-between;gap:8px}header span,dt{color:var(--muted);font-size:13px}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:12px;margin-top:10px}
dd{font-variant-numeric:tabular-nums;font-weight:600}
</style>
