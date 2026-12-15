<script setup lang="ts">
/** 现场读数须手工核对；识别结果只在当前图片、人员和指标内有效。 */
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { Modal } from 'ant-design-vue'
import { ApiError, dutyUpload, errorMessage } from '../api'
import { formatDateTime } from '../../shared/dateTime'
import { displayYuan, intervalLabel, microYuan, roleNames } from './selfGsv'
import { beijingDay, metricNames, temporaryKey, type DutyMember, type DutyMetric, type DutySide, type DutyTask } from './liveDuty'
import GsvScreenshot from './GsvScreenshot.vue'

const props=defineProps<{task?:DutyTask; side:DutySide; shared?:boolean; temporary:DutyMember[]}>()
const emit=defineEmits<{close:[]; saved:[message:string]; stale:[message:string]}>()
const day=ref(beijingDay()), memberId=ref(props.temporary.length===1?props.temporary[0].member_id:null)
const temporaryTask=ref('')
watch([day,memberId],([date,id])=>{temporaryTask.value=id&&/^\d{4}-\d{2}-\d{2}$/.test(date)?temporaryKey(id,date):''},{immediate:true})
const key=computed(()=>props.task?.key || temporaryTask.value)
const original=props.task?.[props.side]
const member=computed(()=>props.task || props.temporary.find(item=>item.member_id===memberId.value))
const title=computed(()=>{
  if(!props.task) return '临时顶班登记'
  if(original) return '更正读数'
  if(props.shared) return '登记交接'
  if(props.side==='start') return props.task.role_code==='HOST'?'上播登记':'接班登记'
  return props.task.role_code==='HOST'?'下播登记':'交班登记'
})
const initialTime=formatDateTime(original?.at || new Date()).slice(0,16).replace(' ','T')
const at=ref(initialTime), metric=ref<DutyMetric|''>(original?.metric || 'PAY_WITH_ANOMALIES'), amount=ref(original?.amount || '')
const note=ref(''), file=shallowRef<File|null>(null), checking=ref(false), readable=ref(false)
const peers=computed(()=>{
  if(!props.task && day.value!==beijingDay()) return []
  return member.value?.peers.filter(peer=>peer.side===props.side) || []
})
const peerKey=ref(props.shared && peers.value.length===1?peers.value[0].key:'')
watch([memberId,day],()=>{peerKey.value=''})
const isHandover=computed(()=>props.shared || !props.task && !!peerKey.value)
const ocr=ref<Partial<Record<DutyMetric,string|null>>>({}), ocrBusy=ref(false), ocrError=ref('')
const busy=ref(false), error=ref(''), dirty=ref(false)
let recognition=0
const candidate=computed(()=>metric.value ? ocr.value[metric.value] : null)
const otherReading=props.task?.[props.side==='start'?'end':'start']
const replaceCandidate=ref(false)
watch([file,metric,amount,candidate],()=>{replaceCandidate.value=false})
function useCandidate() {
  if(!candidate.value) return
  if(amount.value && microYuan(amount.value)!==microYuan(candidate.value) && !replaceCandidate.value) {
    replaceCandidate.value=true
    return
  }
  amount.value=candidate.value
  replaceCandidate.value=false
}
const invalidAmount=computed(()=>amount.value!=='' && microYuan(amount.value)===null)
const ready=computed(()=>!!key.value && !!at.value && !!metric.value && microYuan(amount.value)!==null &&
  (!!file.value || !!original?.image_url) && readable.value && !checking.value &&
  (!props.shared || !!peerKey.value) && (!original || !!note.value.trim()))

watch([at,day,memberId,metric,amount,note,file,peerKey],()=>{dirty.value=true})
async function recognize() {
  const seq=++recognition
  ocr.value={}; ocrError.value=''; ocrBusy.value=false
  if(!file.value || !key.value) return
  const body=new FormData()
  body.set('task_key',key.value); body.set('screenshot',file.value)
  ocrBusy.value=true
  try {
    const result=await dutyUpload<{candidates:Partial<Record<DutyMetric,string|null>>}>('recognize',body)
    if(seq===recognition) ocr.value=result.candidates
  } catch(reason) {
    if(seq!==recognition) return
    if(reason instanceof ApiError && (reason.status===403||reason.status===409)) {
      emit('stale','可办理的班次或权限已变化，请核对当前班次。')
    } else {
      ocrError.value='图片识别暂未成功，请对照截图填写金额。'
    }
  } finally {if(seq===recognition) ocrBusy.value=false}
}
watch([file,key],recognize,{flush:'sync'})
function changeMetric(value:DutyMetric) {
  if(value!==metric.value) {metric.value=value; amount.value=''}
}
function canLeave():boolean|Promise<boolean> {
  if(busy.value) return false
  if(!dirty.value) return true
  return new Promise(resolve=>Modal.confirm({title:'放弃本次填写？',content:'截图和读数尚未保存。',
    okText:'放弃填写',cancelText:'继续填写',onOk:()=>resolve(true),onCancel:()=>resolve(false)}))
}
defineExpose({canLeave})
async function close() {if(await canLeave()) emit('close')}
function unload(event:BeforeUnloadEvent) {if(dirty.value || busy.value) event.preventDefault()}
onMounted(()=>window.addEventListener('beforeunload',unload))
onBeforeUnmount(()=>{recognition++; window.removeEventListener('beforeunload',unload)})
async function save() {
  if(!ready.value || busy.value) return
  busy.value=true; error.value=''
  const form=new FormData()
  form.set('task_key',key.value); form.set('side',props.side)
  form.set('at',at.value+':00+08:00'); form.set('metric',metric.value)
  form.set('amount',amount.value); form.set('expected_revision',String(original?.revision ?? 0))
  if(file.value) form.set('screenshot',file.value)
  if(isHandover.value) form.set('peer_key',peerKey.value)
  if(note.value.trim()) form.set('note',note.value.trim())
  try {
    await dutyUpload<void>('readings',form)
    dirty.value=false
    emit('saved',isHandover.value?'交接读数已保存，待对方核对。':props.task?'读数已保存。':'临时顶班已留证，待运营核准。')
  } catch(reason) {
    const code=reason instanceof ApiError?reason.status:0
    if(code===403 || code===409) emit('stale',code===409?'此读数已有新版本，请重新核对。':'登记权限已变化，请重新核对。')
    else if(code===400) error.value='未能保存，请核对实际时间、交接关系和截图后重试。'
    else error.value=errorMessage(reason)
  } finally {busy.value=false}
}
</script>
<template>
  <a-modal open :title="title" :width="560" :mask-closable="false" :closable="!busy" @cancel="close">
    <form class="duty-form" @submit.prevent="save">
      <template v-if="!task">
        <label>顶班项目与角色<select v-model="memberId" :disabled="busy"><option disabled :value="null">选择本人可参与的直播间</option>
          <option v-for="item in temporary" :key="item.member_id" :value="item.member_id">{{item.project_name}} · {{item.room_name}} · {{roleNames[item.role_code]}}</option></select></label>
        <label>业务日期<input v-model="day" type="date" :disabled="busy" required /></label>
      </template>
      <p v-else class="duty-context">{{task.project_name}} · {{task.room_name}} · {{roleNames[task.role_code]}}
        <template v-if="task.planned_start_at && task.planned_end_at"><br>{{task.business_date}}　{{intervalLabel(task.planned_start_at,task.planned_end_at)}}</template>
      </p>
      <label v-if="shared || !task && peers.length">交接对象<select v-model="peerKey" :disabled="busy">
        <option :disabled="shared" value="">{{shared?'选择交接人员':'本人单独登记'}}</option><option v-for="peer in peers" :key="peer.key" :value="peer.key">{{peer.employee_name}}<template v-if="peer.planned_start_at && peer.planned_end_at"> · {{formatDateTime(peer.planned_start_at).slice(11,16)}}–{{formatDateTime(peer.planned_end_at).slice(11,16)}}</template></option>
      </select></label>
      <label>实际时间<input v-model="at" type="datetime-local" required :disabled="busy" /></label>
      <GsvScreenshot label="后台截图" :file="file" :path="original?.image_url" editable camera :disabled="busy"
        @change="file=$event" @checking="checking=$event" @readable="readable=$event" />
      <fieldset><legend>大屏指标</legend>
        <label v-for="(name,code) in metricNames" :key="code" class="metric-choice">
          <input type="radio" name="duty-metric" :value="code" :checked="metric===code" :disabled="busy" @change="changeMetric(code)" />{{name}}
        </label>
      </fieldset>
      <p>右栏含异常交易金额用于个人 GSV；请逐项核对截图。左栏可留作业务凭据。</p>
      <p v-if="metric && otherReading && metric!==otherReading.metric" class="warning" role="status">
        另一端登记的是「{{metricNames[otherReading.metric]}}」。请核对截图，起止指标一致时才会显示时段差额。
      </p>
      <label>累计金额（元）<input v-model.trim="amount" inputmode="decimal" type="text" autocomplete="off" :disabled="busy" required /></label>
      <p v-if="invalidAmount" role="alert" class="warning">请填写非负数字，最多 16 位整数及 6 位小数。</p>
      <div v-if="file && key" class="recognition" aria-live="polite">
        <span v-if="ocrBusy">正在读取截图金额…</span>
        <template v-else-if="ocrError"><span>{{ocrError}}</span><button type="button" @click="recognize" :disabled="busy">重新识别</button></template>
        <template v-else-if="candidate"><span>所选指标的候选金额 {{displayYuan(candidate)}} 元</span>
          <template v-if="replaceCandidate"><span>替换已填写的 {{amount}} 元？</span><button type="button" @click="replaceCandidate=false">保留手填值</button></template>
          <button type="button" :disabled="busy" @click="useCandidate">{{replaceCandidate?'确认替换':'采用候选金额'}}</button></template>
        <span v-else>{{metric?'所选指标未识别出可靠金额，请对照原图手填。':'请核对原图，选择要登记的指标。'}}</span>
      </div>
      <label v-if="original">更正说明<textarea v-model.trim="note" rows="2" maxlength="240" :disabled="busy" required /></label>
      <p v-if="error" role="alert" class="warning">{{error}}</p>
    </form>
    <template #footer><a-button :disabled="busy" @click="close">取消</a-button>
      <a-button type="primary" :loading="busy" :disabled="!ready" @click="save">核对并保存</a-button></template>
  </a-modal>
</template>
<style scoped>
.duty-form{display:grid;gap:14px}.duty-form label:not(.metric-choice){display:grid;gap:5px;font-weight:550}
.duty-form input:not([type=radio]),.duty-form textarea,.duty-form select{min-width:0;width:100%;padding:8px 10px;font:inherit;font-weight:400;border:1px solid #a6b2c3;border-radius:6px;background:var(--surface)}
.duty-form fieldset{margin:0;min-width:0;padding:0;border:0}.duty-form legend{font-weight:550;padding:0;margin-bottom:4px}
.metric-choice{display:flex;gap:8px;align-items:flex-start;min-height:32px;padding:5px 0;line-height:1.5}.metric-choice input{accent-color:var(--primary);margin-top:4px}
.duty-context,.recognition{border-radius:6px;background:var(--canvas);padding:9px 12px;color:var(--muted)}
.duty-form p{margin:0}.recognition{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.recognition button{border:0;background:none;padding:3px;color:var(--primary);cursor:pointer}
.warning{color:#9b4834}
</style>
