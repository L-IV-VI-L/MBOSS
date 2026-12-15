<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { businessToday, offsetDay } from './shiftDates'
import { formatDateTime } from '../shared/dateTime'
import ScheduleCrew, {type SchedulePerson} from './ScheduleCrew.vue'

type Day = {date:string;state:'OK'|'OCCUPIED'|'INELIGIBLE'}
type Preview = {base_revision_no:number;business_date:string;shift_code:string;planned_start_at:string;planned_end_at:string;crew:SchedulePerson[];days:Day[]}
const props=defineProps<{shift:number;label:string;day:string}>()
const emit=defineEmits<{close:[];saved:[]}>()
const path='/api/pm/shifts/'+props.shift+'/repeat/'
const today=businessToday(), first=ref(offsetDay(props.day<today?today:props.day,1)), count=ref(7)
const last=computed(()=>offsetDay(first.value,count.value-1))
const preview=ref<Preview>(), dates=ref<string[]>([]), loading=ref(false), saving=ref(false), error=ref('')
const time=(stamp:string)=>formatDateTime(stamp).slice(11,16)
const weekday=(day:string)=>new Date(day+'T00:00:00Z').getUTCDay()
const weeks='日一二三四五六'
const available=computed(()=>preview.value?.days.filter(row=>row.state==='OK') ?? [])
const overnight=computed(()=>preview.value && formatDateTime(preview.value.planned_end_at).slice(0,10)!==preview.value.business_date)
const longShift=computed(()=>preview.value && Date.parse(preview.value.planned_end_at)-Date.parse(preview.value.planned_start_at)>86400000)
const touches=(day:string,chosen:string[])=>!!longShift.value && chosen.some(other=>Math.abs(Date.parse(day)-Date.parse(other))===86400000)
let generation=0, requestId=''
async function load() {
  const ticket=++generation
  preview.value=undefined; dates.value=[]; loading.value=false; error.value=''
  if(!first.value || first.value<today || !last.value || last.value<first.value) {
    error.value='请选择今天或之后的起始日期。'
    return
  }
  loading.value=true
  try {
    const params=new URLSearchParams({date_from:first.value,date_to:last.value})
    const data=await request<Preview>(path+'?'+params)
    if(ticket===generation) preview.value=data
  } catch(e) {
    if(ticket===generation) error.value=e instanceof ApiError && e.status===409
      ? '原排班的人员资料已变化，请返回排班列表核对任职。'
      : errorMessage(e,'请确认原班次未取消、无待审核改班，且日期范围正确。')
  } finally { if(ticket===generation) loading.value=false }
}
function selectAll(workdays=false) {
  const selected:string[]=[]
  for(const {date} of available.value) {
    if(workdays && [0,6].includes(weekday(date))) continue
    if(!touches(date,selected)) selected.push(date)
  }
  dates.value=selected
}
async function save() {
  if(!preview.value || !dates.value.length || saving.value || loading.value) return
  saving.value=true; error.value=''
  const selected=[...dates.value].sort()
  try {
    await request(path,'POST',{base_revision_no:preview.value.base_revision_no,dates:selected},requestId)
    message.success('已生成 '+selected.length+' 条排班草稿，请核对后发布。')
    emit('saved')
  } catch(e) {
    if(e instanceof ApiError && e.status===409) {
      await load()
      if(!error.value) error.value='原班次或时段可用情况已变化，本次未生成草稿。请核对后重新选择。'
    } else error.value=errorMessage(e,'请核对日期、班次状态及人员有效期后重试。')
  } finally { saving.value=false }
}
watch(dates,()=>{requestId=crypto.randomUUID()},{deep:true,immediate:true})
watch([first,count],load,{immediate:true})
</script>
<template>
  <a-modal open title="复用排班" :width="720" :closable="!saving" :keyboard="!saving" :mask-closable="false"
    :ok-text="'生成 '+dates.length+' 条草稿'" cancel-text="取消" :confirm-loading="saving"
    :cancel-button-props="{disabled:saving}" :ok-button-props="{disabled:!dates.length || loading || !preview}" @ok="save" @cancel="emit('close')">
    <div class="repeat-body" :class="{monthly:count===31}">
      <section class="source">
        <strong>{{label}}</strong>
        <template v-if="preview">
          <b>{{time(preview.planned_start_at)}} – {{overnight?'次日 ':''}}{{time(preview.planned_end_at)}}</b>
          <ScheduleCrew :people="preview.crew" />
        </template>
      </section>
      <div class="period">
        <label class="start">起始日期 <input v-model="first" type="date" :min="today" :disabled="saving"></label>
        <a-radio-group v-model:value="count" button-style="solid" :disabled="saving" aria-label="可选日期范围">
          <a-radio-button v-for="n in [7,14,31]" :key="n" :value="n">{{n}} 天</a-radio-button>
        </a-radio-group>
      </div>
      <a-alert v-if="error" type="error" :message="error" show-icon role="alert" />
      <p v-if="loading" role="status">正在核对直播间、人员和排班冲突…</p>
      <a-button v-else-if="!preview" :disabled="saving" @click="load">重新检查</a-button>
      <template v-else>
        <div class="tools">
          <strong>选择要排班的日期</strong>
          <a-button type="link" size="small" :disabled="saving || !available.length" @click="selectAll()">全选可用日</a-button>
          <a-button type="link" size="small" :disabled="saving || !available.length" @click="selectAll(true)">仅周一至周五</a-button>
          <a-button type="link" size="small" :disabled="saving || !dates.length" @click="dates=[]">清空</a-button>
        </div>
        <div class="calendar">
          <template v-if="count===31">
            <span v-for="d in preview.days.slice(0,7)" :key="'week-'+d.date" class="weekday" aria-hidden="true">周{{weeks[weekday(d.date)]}}</span>
          </template>
          <label v-for="d in preview.days" :key="d.date" :class="{selected:dates.includes(d.date),blocked:d.state!=='OK' || touches(d.date,dates)}">
            <input v-model="dates" type="checkbox" :value="d.date" :aria-label="d.date" :disabled="saving || d.state!=='OK' || touches(d.date,dates)">
            <span class="day-name">周{{weeks[weekday(d.date)]}}</span>
            <strong>{{d.date.slice(5).replace('-','/')}}</strong>
            <small v-if="d.state!=='OK'">{{d.state==='OCCUPIED'?'已有排班':'条件不符'}}</small>
            <small v-else-if="touches(d.date,dates)">相邻冲突</small>
          </label>
        </div>
        <p v-if="available.length!==preview.days.length" class="note">已有排班表示直播间或人员被占用。条件不符时，请核对项目、直播间和人员的有效期及权限。</p>
        <p v-if="longShift" class="note">本班超过 24 小时，不能连续两天套用。</p>
        <p>已选 <strong>{{dates.length}}</strong> 天。每天生成独立草稿，原班次保持不变。请到「排班发布」核对后发布。</p>
      </template>
    </div>
  </a-modal>
</template>
<style scoped>
.repeat-body{display:grid;gap:16px;margin-block:16px;overflow-wrap:anywhere}
.source{background:var(--surface-subtle,#f5f8fc);border-radius:10px;padding:14px;display:grid;gap:5px}
.source b{font-size:18px;font-variant-numeric:tabular-nums}
.period,.start,.tools{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.period :deep(.ant-radio-group){display:inline-flex;flex-direction:row}
.period,.tools{justify-content:space-between}
.start input{padding:5px 10px;border:1px solid var(--border,#cbd5e1);border-radius:7px}
.tools strong{margin-right:auto}
.calendar{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:8px;max-height:40vh;overflow:auto;padding:1px}
.calendar label{border:1px solid var(--border,#dae2ea);border-radius:9px;padding:8px;cursor:pointer;display:grid;grid-template-columns:1fr auto;align-items:center;align-content:start;gap:3px;color:var(--muted)}
.calendar input{accent-color:var(--primary,#1565d8);grid-column:2;grid-row:1}
.weekday{display:none}
.calendar strong,.calendar small{grid-column:1/-1}
.calendar strong{font-size:16px;font-variant-numeric:tabular-nums;color:var(--text,#152d45)}
.calendar label.selected,.calendar label:not(.blocked):hover{border-color:var(--primary,#1565d8);background:#eff6ff;color:#1659be}
.calendar label.blocked{background:#f5f6f8;cursor:default}
.calendar small,.note{color:#92520c}
p{margin:0;font-size:13px}
@media(min-width:671px){
  .monthly{gap:10px;margin-block:10px}
  .monthly .source{grid-template-columns:3fr 2fr;gap:2px 12px;padding:12px}
  .monthly .schedule-crew{grid-column:2;grid-row:1/3;align-self:center}
  .monthly .weekday{display:block;color:var(--muted);font-size:13px;text-align:center}
  .monthly .day-name{display:none}
  .monthly .calendar{gap:6px;max-height:none}
  .monthly .calendar label{padding:7px}
  .monthly .calendar strong{grid-row:1;grid-column:1;font-size:14px}
}
@media(max-width:670px){.calendar{grid-template-columns:repeat(4,minmax(0,1fr))}}
</style>
