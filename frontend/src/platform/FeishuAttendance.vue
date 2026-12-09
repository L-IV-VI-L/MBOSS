<script setup lang="ts">
/** 打卡按飞书工作日分组，HR 核对每天的计薪天数后生成月出勤草稿。 */
import { computed, ref, watch } from 'vue'
import {formatDecimal} from '../shared/decimal'
import { message } from 'ant-design-vue'
import AttendanceAssignment from './AttendanceAssignment.vue'
import {errorMessage, request} from './api'

const props=defineProps<{canSync:boolean; initialMonth?:string}>()
const emit=defineEmits<{saved:[]}>()
type Clock={id:string; time:string|null; result:string; supplement:string}
type Entry={result_id:string; segments:{in:Clock;out:Clock;shift_type:number}[]}
type Day={day:string;entries:Entry[];suggested:string|null;note:string;units?:string;reason?:string}
type Decisions=Record<string,{units:string;reason:string}>
type Preview={employee_no?:string;days:Day[];base_id?:number|null;issue?:string;previous_review?:{days:Decisions;required_units:string}}
const modal=ref(false), reading=ref(false), saving=ref(false), historical=ref(false), error=ref('')
const month=ref(''), assignment=ref<number>(), file=ref<File>(), response=ref<unknown>()
const preview=ref<Preview>(), required=ref(''), changeReason=ref('')
const decisions=ref<Decisions>({})
let generation=0
const states:Record<string,string>={Normal:'正常',Late:'迟到',Early:'早退',Lack:'缺卡',Todo:'尚未打卡',NoNeedCheck:'无需打卡',
  SystemCheck:'系统打卡',Invalid:'无效',SeriousLate:'严重迟到',None:'无状态'}
function clear(){
  ++generation; preview.value=undefined;response.value=undefined;error.value='';reading.value=false
  decisions.value={};required.value='';changeReason.value=''
}
function open(){
  clear();month.value=props.initialMonth || '';assignment.value=undefined;file.value=undefined
  historical.value=false;modal.value=true
}
function pick(event:Event){ clear();file.value=(event.target as HTMLInputElement).files?.[0] }
function close(){ if(!saving.value){clear();modal.value=false} }
watch([month,assignment],clear,{flush:'sync'})
const path='/api/hr/attendance-months/'
async function read(){
  if(!month.value || !assignment.value || !file.value) return
  clear();const token=generation;reading.value=true
  try{
    let parsed:unknown
    try{parsed=JSON.parse(await file.value.text())}catch{throw new Error('请选择有效的飞书 JSON 响应文件。')}
    if(token!==generation)return
    const result=await request<Preview>(path+'feishu/preview/','POST',{assignment_id:assignment.value,period_month:month.value+'-01',response:parsed})
    if(token!==generation)return
    if(result.issue){error.value=result.issue;return}
    response.value=parsed;preview.value=result
    decisions.value=Object.fromEntries(result.days.map(d=>[d.day,{units:d.suggested??'',reason:''}]))
    if(result.previous_review){
      required.value=result.previous_review.required_units
      decisions.value=Object.fromEntries(Object.entries(result.previous_review.days).map(([day,value])=>[day,{...value}]))
    }
  }catch(cause){if(token===generation)error.value=cause instanceof Error ? cause.message : errorMessage(cause)}
  finally{if(token===generation)reading.value=false}
}
function needsNote(row:Day){
  return row.suggested===null || Number(row.suggested)!==Number(decisions.value[row.day]?.units)
}
const total=computed(()=>(preview.value?.days??[]).reduce((sum,day)=>sum+Math.round(Number(decisions.value[day.day]?.units||0)*1000),0)/1000)
function inputText(event:Event){return (event.target as HTMLInputElement).value}
const sameReview=computed(()=>{
  const previous=preview.value?.previous_review
  return !!previous && Number(previous.required_units)===Number(required.value) && Object.entries(previous.days).every(([day,old])=>{
    const next=decisions.value[day]
    return next?.units!=='' && Number(next?.units)===Number(old.units) && next?.reason.trim()===old.reason
  })
})
async function save(){
  if(!preview.value || saving.value) return
  error.value=''
  for(const day of preview.value.days){
    const value=decisions.value[day.day]
    if(!value?.units || (needsNote(day) && !value.reason.trim())){error.value=day.day+' 请填写计薪天数和核对说明。';return}
  }
  if(!required.value || (preview.value.base_id && !sameReview.value && !changeReason.value.trim())){error.value='请核对本月应出勤天数，更改已有记录时填写更正依据。';return}
  saving.value=true
  try{
    const result=await request<{id:number;status_code:string}>(path+'feishu/apply/','POST',{assignment_id:assignment.value,
      period_month:month.value+'-01',response:response.value,base_id:preview.value.base_id??null,
      required_units:required.value,days:decisions.value,adjustment_reason:changeReason.value})
    message.success('月度出勤 #'+result.id+(result.status_code==='CONFIRMED' ? ' 已确认' : ' 已登记，可在台账核对并确认'))
    modal.value=false;clear();emit('saved')
  }catch(cause){error.value=errorMessage(cause)}
  finally{saving.value=false}
}
async function showEvidence(id:number){
  clear();historical.value=true;modal.value=true;reading.value=true;const token=generation
  try{
    const result=await request<Preview>(path+id+'/feishu-evidence/')
    if(token===generation)preview.value=result
  }catch(cause){if(token===generation)error.value=errorMessage(cause)}
  finally{if(token===generation)reading.value=false}
}
defineExpose({showEvidence})
function display(clock:Clock){
  const stamp=clock.time?.slice(0,16).replace('T',' ')
  return [states[clock.result]||clock.result||'待核',stamp,clock.id&&'流水 '+clock.id].filter(Boolean).join(' · ')
}
</script>
<template>
  <a-button v-if="canSync" @click="open">核对飞书打卡</a-button>
  <a-modal :open="modal" :title="historical?'飞书打卡明细':'核对飞书打卡'" :width="720" :footer="null"
    :closable="!saving" :mask-closable="!saving" :keyboard="!saving" destroy-on-close @cancel="close">
    <div class="feishu">
      <template v-if="!historical">
        <p>模拟联调按飞书工号匹配任用，跨夜班随飞书工作日归档。HR 核对后，再从月度出勤台账确认。</p>
        <div class="picker">
          <label>出勤月份<input type="month" v-model="month" :disabled="saving" /></label>
          <AttendanceAssignment v-model="assignment" kind="attendance" :month="month" :disabled="saving" />
          <label>模拟打卡响应（JSON）<input type="file" accept=".json,application/json" :disabled="saving" @change="pick" /></label>
          <a-button :loading="reading" :disabled="!month || !assignment || !file || saving" @click="read">读取打卡结果</a-button>
        </div>
      </template>
      <p v-if="error" role="alert">{{error}}</p>
      <p v-if="historical && reading" role="status">正在读取原始打卡依据…</p>
      <form v-if="preview" @submit.prevent="save">
        <h3>{{preview.employee_no ? '工号 '+preview.employee_no+' · ' : ''}}{{preview.days.length}} 个工作日</h3>
        <article v-for="day in preview.days" :key="day.day" :aria-label="day.day">
          <h4>{{day.day}}</h4><p>{{day.note}}</p>
          <details><summary>查看原始打卡</summary><div v-for="entry in day.entries" :key="entry.result_id">
            <strong>结果 {{entry.result_id}}</strong><div v-for="(s,index) in entry.segments" :key="index">
              <p>上班 {{display(s.in)}}</p><p>下班 {{display(s.out)}}</p>
            </div></div></details>
          <p v-if="historical">计薪 {{formatDecimal(day.units)}} 天<span v-if="day.reason"> · {{day.reason}}</span></p>
          <div v-else class="decision"><label>计薪天数<input :value="decisions[day.day].units" @input="decisions[day.day].units=inputText($event)" type="number" min="0" max="1" step=".001" required :disabled="saving" /></label>
            <label>核对说明<input v-model="decisions[day.day].reason" :required="needsNote(day)" maxlength="255" :disabled="saving" /></label></div>
        </article>
        <div v-if="!historical" class="confirm">
          <label>本月应出勤天数<input :value="required" @input="required=inputText($event)" type="number" min="0" max="31" step=".001" required :disabled="saving" /></label>
          <label v-if="preview.base_id && !sameReview">更正出勤 #{{preview.base_id}} 的依据<input v-model="changeReason" maxlength="255" required :disabled="saving" /></label>
          <p>本次实际计薪出勤合计 <strong>{{formatDecimal(total)}}</strong> 天</p>
          <a-button html-type="submit" type="primary" :loading="saving">{{sameReview?'沿用出勤 #'+preview.base_id:'保存待确认出勤'}}</a-button>
        </div>
      </form>
    </div>
  </a-modal>
</template>
<style scoped>
.feishu{min-width:0;overflow-wrap:anywhere}.feishu h3,.feishu h4,.feishu p{margin:6px 0}.feishu article{border-block-start:1px solid var(--line);padding:12px 0}
.picker,.decision,.confirm{display:flex;align-items:end;flex-wrap:wrap;gap:10px 14px}.feishu label{display:grid;gap:4px;max-width:100%}
.feishu input{max-width:100%;min-width:0}.feishu details{margin:6px 0}.feishu summary{cursor:pointer;color:var(--primary)}.feishu [role=alert]{color:var(--danger)}.confirm{padding-top:12px;border-block-start:1px solid var(--line)}
</style>
