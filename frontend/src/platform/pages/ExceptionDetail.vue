<script setup lang="ts">
/** 按详情返回的可办动作展示表单。每次提交带入打开时的版本和同一份表单的重试键。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { message, Skeleton as ASkeleton } from 'ant-design-vue'
import { ApiError, errorMessage, request } from '../api'
import { session } from '../session'
import { onVisibleRefresh, temporaryFailure, visibleSnapshot } from '../refresh'
import { formatDateTime } from '../../shared/dateTime'
import { exceptionApi, exceptionStates, stateColors, sourceTypes, type Action, type Detail, type Options, type Saved } from '../projectExceptions'
import ShiftOperatingDay from '../ShiftOperatingDay.vue'

const props=defineProps<{itemId:number}>()
const emit=defineEmits<{close:[];changed:[]}>()
type Mode=Action | 'return'
type Choices=Options & {verification_shifts:{id:number;label:string;date:string}[]}
const labels={assign:'分派任务',feedback:'提交执行反馈',review:'复盘通过',return:'退回执行'} as const
const eventLabels:Record<string,string>={CREATE:'登记异常',ASSIGN:'分派任务',FEEDBACK:'执行反馈',RETURN:'退回执行',CLOSE:'复盘通过',REVIEW:'复盘'}
const record=ref<Detail>(),mode=ref<Mode>(),choices=ref<Choices>(),busy=ref(false),saving=ref(false),optionsBusy=ref(false)
const newer=ref<Detail>(), warning=ref('')
const error=ref(''),formError=ref(''),optionError=ref('')
const assignee=ref<number>(),due=ref(''),note=ref(''),evidence=ref(''),verification=ref<number>(),sourceShift=ref<number>()
const canReadShifts=computed(()=>session.menus.some(menu=>menu.code==='pm.shift.menu.manage'))
const canReadProject=computed(()=>session.menus.some(menu=>menu.code==='pm.project.menu.manage'))
const path=exceptionApi+props.itemId+'/'
const has = (action:Action) => record.value?.actions.includes(action)
let seq=0,optionSeq=0,revision=0,active=true,fingerprint='',key=''
function cancel(){
  ++optionSeq;mode.value=undefined;choices.value=undefined;optionsBusy.value=false;optionError.value='';formError.value=''
  note.value='';due.value='';evidence.value='';assignee.value=undefined;verification.value=undefined;fingerprint=''
}
async function read(quiet=false){
  const token=++seq;busy.value=true;error.value='';warning.value=''
  try{
    const result=await request<Detail>(path)
    if(token!==seq)return
    if(mode.value && !result.actions.includes(mode.value==='return'?'review':mode.value)){
      cancel();message.info('该办理动作已不可用，请核对最新状态。')
    }
    if((quiet || mode.value) && record.value){
      record.value=visibleSnapshot(record.value,result)
      newer.value=JSON.stringify(record.value)===JSON.stringify(result)?undefined:result
      if(mode.value)void readOptions(true)
    }else{record.value=result;newer.value=undefined}
  }catch(cause){
    if(token!==seq)return
    if(temporaryFailure(cause) && record.value)warning.value='更新失败，当前保留上次记录和已填内容。'
    else{record.value=undefined;newer.value=undefined;sourceShift.value=undefined;cancel();error.value=errorMessage(cause)}
  }
  finally{if(token===seq)busy.value=false}
}
function adopt(){
  if(!newer.value)return
  record.value=newer.value;newer.value=undefined;revision=record.value.revision;fingerprint=''
}
async function readOptions(quiet=false){
  const token=++optionSeq;if(!quiet)choices.value=undefined
  optionsBusy.value=!choices.value;optionError.value=''
  try{
    const result=await request<Choices>(exceptionApi+'options/?exception_id='+props.itemId)
    if(token===optionSeq){
      choices.value=result
      if(assignee.value && !result.assignees.some(item=>item.id===assignee.value))assignee.value=undefined
      if(verification.value && !result.verification_shifts.some(item=>item.id===verification.value))verification.value=undefined
    }
  }catch(cause){if(token===optionSeq){if(!temporaryFailure(cause))choices.value=undefined;optionError.value=errorMessage(cause)}}
  finally{if(token===optionSeq)optionsBusy.value=false}
}
function start(next:Mode){
  if(!record.value || newer.value)return
  cancel();revision=record.value.revision;mode.value=next;void readOptions()
}
async function submit(){
  const task=mode.value
  if(!task || !record.value || saving.value || newer.value || optionError.value || !note.value.trim())return
  if(task==='assign' && (!assignee.value || !due.value))return
  if(task!=='assign' && !verification.value && !evidence.value.trim())return
  const body={revision,note:note.value.trim(),...(task==='assign' ? {assignee_id:assignee.value,due_on:due.value} :
    {evidence:evidence.value.trim(),...(verification.value?{verification_shift_id:verification.value}:{}),
      ...(task==='review'||task==='return'?{decision:task==='review'?'CLOSE':'RETURN'}:{})})}
  const command=task==='return'?'review':task
  const bodyText=command+JSON.stringify(body)
  if(bodyText!==fingerprint){fingerprint=bodyText;key=crypto.randomUUID()}
  saving.value=true;formError.value=''
  try{
    const result=await request<Saved>(path+command+'/','POST',body,key)
    if(!active)return
    message.success('异常已更新为'+exceptionStates[result.status]);cancel();emit('changed');await read()
  }catch(cause){
    if(!active)return
    formError.value=errorMessage(cause)
    if(cause instanceof ApiError && [400,403,409].includes(cause.status)){emit('changed');await read()}
  }finally{if(active)saving.value=false}
}
onVisibleRefresh(()=>{if(!saving.value && !busy.value)void read(true)})
onMounted(()=>{void read()})
onBeforeUnmount(()=>{active=false;++seq;++optionSeq})
</script>
<template>
  <a-drawer open title="异常详情" :width="'min(620px,100vw)'" :mask-closable="!saving && !mode" :closable="!saving" :keyboard="!saving && !mode" @close="emit('close')">
    <a-skeleton v-if="busy && !record" :paragraph="{rows:5}" aria-label="正在读取异常详情"/>
    <a-alert v-else-if="error" type="error" show-icon :message="error" role="alert"><template #action><a-button @click="read()">重试</a-button></template></a-alert>
    <article v-else-if="record" class="exception-detail">
      <p v-if="warning && !mode" role="status">{{warning}}</p>
      <p v-if="newer && !mode" role="status">单据有更新 <a-button type="link" @click="adopt">查看新版</a-button></p>
      <header><h2 v-if="'title' in record">{{record.title}}</h2><a-tag v-if="'status' in record" :color="stateColors[record.status]">{{exceptionStates[record.status] || record.status}}</a-tag></header>
      <dl><div v-if="'project_name' in record"><dt>品牌项目</dt><dd>{{record.project_name || '—'}}</dd></div><div v-if="'month' in record"><dt>业务月份</dt><dd>{{record.month}}</dd></div>
        <div v-if="'assignee_id' in record"><dt>执行人</dt><dd>{{record.assignee_label || (record.assignee_id===null?'待分派':'—')}}</dd></div><div v-if="'due_on' in record"><dt>截止日期</dt><dd>{{record.due_on || '—'}}</dd></div>
        <div v-if="'source_type' in record" class="full"><dt>发现来源</dt><dd>{{sourceTypes[record.source_type] || record.source_type}}<span v-if="record.source_label"> · {{record.source_label}}</span>
          <a-button v-if="record.source_label && record.source_type==='SHIFT' && canReadShifts" type="link" @click="sourceShift=record.source_id">查看来源班次</a-button>
          <router-link v-if="record.source_label && record.source_type==='HEALTH' && canReadProject" :to="{path:'/pm/projects',query:{view_project:String(record.project_id),health_request:String(record.source_id)}}">查看健康灯原单</router-link>
          <router-link v-if="record.source_label && record.source_type==='RECEIPT' && record.project_id && record.month && session.menus.some(menu=>menu.code==='pm.month_result.menu.manage')"
            :to="{path:'/pm',query:{project_id:String(record.project_id),period_month:record.month,client_receipt:String(record.source_id)},hash:'#client-deliveries'}">查看本版客户回执</router-link>
        </dd></div><div v-if="'description' in record" class="full"><dt>异常说明</dt><dd>{{record.description}}</dd></div>
      </dl>
      <a-space wrap v-if="record.actions.length && !newer">
        <a-button v-if="has('assign')" type="primary" @click="start('assign')">分派任务</a-button>
        <a-button v-if="has('feedback')" type="primary" @click="start('feedback')">提交执行反馈</a-button>
        <a-button v-if="has('review')" type="primary" @click="start('review')">复盘通过</a-button>
        <a-button v-if="has('review')" @click="start('return')">退回执行</a-button>
      </a-space>
      <section aria-label="办理记录"><h3>办理记录</h3>
        <ol><li v-for="(ev,index) in record.events" :key="index">
          <strong v-if="ev.action">{{eventLabels[ev.action] || ev.action}}</strong><span v-if="ev.actor"> · {{ev.actor}}</span><small v-if="ev.created_at">{{formatDateTime(ev.created_at)}}</small>
          <p v-if="ev.assignee_label">执行人 · {{ev.assignee_label}}</p><p v-if="ev.due_on">截止日期 · {{ev.due_on}}</p>
          <p v-if="ev.note">{{ev.note}}</p><p v-if="ev.evidence">验证依据 · {{ev.evidence}}</p>
          <p v-if="ev.verification_shift_label">验证班次 · {{ev.verification_shift_label}}
            <a-button v-if="canReadShifts && ev.verification_shift_id" type="link" @click="sourceShift=ev.verification_shift_id">查看验证班次</a-button></p>
        </li></ol>
      </section>
    </article>
    <a-modal v-if="mode" open :title="labels[mode]" :mask-closable="false" :closable="!saving" :keyboard="!saving" @cancel="cancel">
      <form id="exception-action" class="exception-form" @submit.prevent="submit">
        <p>{{record?.title}} · {{record?.project_name || '—'}} · {{record?.month}}</p>
        <p v-if="warning" role="status">{{warning}}</p>
        <p v-if="newer" role="status">单据有更新，已保留办理意见。<a-button type="link" @click="adopt">查看新版</a-button></p>
        <a-alert v-if="optionError" type="error" :message="optionError" role="alert"><template #action><a-button @click="readOptions()">重试</a-button></template></a-alert>
        <p v-if="optionsBusy" role="status">正在读取可用选项…</p>
        <template v-if="mode==='assign'">
          <label>执行人（必填）<select v-model="assignee" aria-label="执行人" required :disabled="saving || optionsBusy">
            <option :value="undefined" disabled>选择项目成员</option><option v-for="person in choices?.assignees" :key="person.id" :value="person.id">{{person.label}}</option>
          </select></label>
          <p v-if="choices && !choices.assignees.length">没有可分派的成员，请核对该项目的人员任用及账号。</p>
          <label>截止日期（必填）<input v-model="due" type="date" aria-label="截止日期" required :disabled="saving"></label>
        </template>
        <label>{{mode==='assign'?'任务要求':mode==='feedback'?'执行反馈':mode==='return'?'退回原因':'复盘结论'}}（必填）
          <textarea v-model.trim="note" :aria-label="mode==='assign'?'任务要求':mode==='feedback'?'执行反馈':mode==='return'?'退回原因':'复盘结论'" rows="3" required maxlength="2000" :disabled="saving"></textarea></label>
        <template v-if="mode!=='assign'">
          <label>验证班次<select v-model="verification" aria-label="验证班次" :disabled="saving || optionsBusy"><option :value="undefined">使用其他验证依据</option>
            <option v-for="shift in choices?.verification_shifts" :key="shift.id" :value="shift.id">{{shift.label}}</option>
          </select></label>
          <label>验证依据{{verification?'':'（必填）'}}<textarea v-model.trim="evidence" aria-label="验证依据" rows="2" :required="!verification" maxlength="2000" :disabled="saving" placeholder="填写复核数据、记录日期或凭据编号"></textarea></label>
        </template>
        <a-alert v-if="formError" type="error" role="alert" show-icon :message="formError"/>
      </form>
      <template #footer><a-button :disabled="saving" @click="cancel">取消</a-button>
        <a-button type="primary" form="exception-action" html-type="submit" :loading="saving" :disabled="!!newer || !!optionError || mode==='assign' && !choices?.assignees.length">{{mode==='review'?'确认关闭异常':mode==='return'?'确认退回':mode==='assign'?'确认分派':'提交反馈'}}</a-button>
      </template>
    </a-modal>
  </a-drawer>
  <ShiftOperatingDay v-if="sourceShift" :shift-id="sourceShift" hide-exception-link @close="sourceShift=undefined"/>
</template>
<style scoped>
.exception-detail{display:grid;gap:var(--space-5);overflow-wrap:anywhere}.exception-detail header{display:flex;align-items:baseline;justify-content:space-between;gap:var(--space-2)}
.exception-detail h2,.exception-detail h3,.exception-detail dl,.exception-detail dd,.exception-detail ol{margin:0}
.exception-detail h2{font-size:18px}.exception-detail h3{font-size:16px}.exception-detail dl{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:var(--space-4)}
.exception-detail dt,.exception-detail small{color:var(--muted);font-size:13px}.exception-detail dd,.exception-detail li p{white-space:pre-wrap}.exception-detail .full{grid-column:1/-1}
.exception-detail section{border-block-start:1px solid var(--line);padding-block-start:var(--space-4)}.exception-detail ol{padding-inline-start:var(--space-5)}.exception-detail li{padding:var(--space-3) 0;border-block-end:1px solid var(--line)}
.exception-detail small{display:block}.exception-detail li p{margin:var(--space-1) 0 0}.exception-detail a{margin-inline-start:var(--space-2)}
</style>
