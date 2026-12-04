<script setup lang="ts">
/** 复用个人台账端点查看原图、核对交接、比对实际参与段，不在浏览器生成归因。 */
import { computed, ref } from 'vue'
import { ApiError, errorMessage, request } from '../api'
import { formatDateTime } from '../../shared/dateTime'
import { displayYuan, intervalLabel, roleNames } from './selfGsv'
import { dutyBase, gsvStates, metricNames, readingStatus, type DutyMode, type DutySide, type DutyTask } from './liveDuty'
import GsvScreenshot from './GsvScreenshot.vue'
const props=defineProps<{task:DutyTask; mode:DutyMode; side?:DutySide}>()
const emit=defineEmits<{close:[]; saved:[message:string]; stale:[message:string]; correct:[side:DutySide]}>()
const sides:DutySide[]=['start','end']
const shown=computed(()=>props.mode==='ack' && props.side?[props.side]:sides)
const labels=computed(()=>props.task.role_code==='HOST'?{start:'上播',end:'下播'}:{start:'接班',end:'交班'})
const title=computed(()=>({review:'核准实际参与段',ack:'核对交接',manager:'确认个人 GSV',detail:'查看记录'})[props.mode])
const note=ref(''), disagree=ref(false), busy=ref(false), error=ref('')
const selected=ref<number|null>(props.task.participant_options.length===1?props.task.participant_options[0].id:null)
const readable=ref({start:false,end:false})
const history=ref<{side:DutySide;revision:number}|null>(null)
const historyVersion=computed(()=>history.value && props.task[history.value.side]?.history.find(v=>v.revision===history.value!.revision))
const confirmable=computed(()=>{
  if(props.mode==='ack' && props.side) return !!props.task[props.side]?.can_ack && readable.value[props.side]
  if(props.mode==='manager') return props.task.gsv?.status==='PENDING_MANAGER' && readable.value.start && readable.value.end
  return props.mode==='review' && !!selected.value && !!props.task.start && !!props.task.end && readable.value.start && readable.value.end
})
async function submit() {
  if(busy.value || !confirmable.value || (disagree.value && !note.value.trim())) return
  busy.value=true; error.value=''
  try {
    if(props.mode==='manager' && props.task.gsv?.review_id) {
      await request(dutyBase+'reviews/'+props.task.gsv.review_id+'/gsv/','POST',{
        decision:disagree.value?'return':'confirm',reason:note.value.trim()})
      emit('saved',disagree.value?'已退回补证，原因可在员工台账查看。':'部门经理已确认，本段已计入个人 GSV。')
    } else if(props.mode==='review') {
      await request(dutyBase+'review/','POST',{task_key:props.task.key,participant_id:selected.value,
        start_revision:props.task.start!.revision,end_revision:props.task.end!.revision})
      emit('saved','已核准实际参与段，读数已关联个人台账。')
    } else if(props.side) {
      const reading=props.task[props.side]!
      await request(dutyBase+'readings/'+reading.id+'/ack/','POST',{expected_revision:reading.revision,
        decision:disagree.value?'dispute':'confirm',...(disagree.value?{note:note.value.trim()}:{})})
      emit('saved',disagree.value?'差异已登记，可核对原图并更正。':'交接已核对，双方共用此读数。')
    }
  } catch(reason) {
    const code=reason instanceof ApiError?reason.status:0
    if(code===403 || code===409) emit('stale','登记版本、实际参与段或权限已变化，请重新核对。')
    else error.value=code===400?'请核对起止读数、交接状态及实际参与段后重试。':errorMessage(reason)
  } finally {busy.value=false}
}
</script>
<template>
  <a-modal open :title="title" :width="580" :closable="!busy" :mask-closable="false" @cancel="!busy && emit('close')">
    <div class="duty-record">
      <p class="context"><strong>{{task.project_name}} · {{task.room_name}}</strong><br />{{task.business_date}} · {{task.employee_name}} · {{roleNames[task.role_code]}}</p>
      <section v-for="k in shown" :key="k" :aria-label="labels[k]+'读数'">
        <header><h3>{{labels[k]}}读数</h3><span v-if="task[k]">{{readingStatus(task[k]!)}} · 第 {{task[k]!.revision}} 版</span></header>
        <template v-if="task[k]">
          <p v-if="task[k]!.peer_name">交接对象　{{task[k]!.peer_name}}<template v-if="task[k]!.author_name">　·　登记人 {{task[k]!.author_name}}</template></p>
          <p>{{formatDateTime(task[k]!.at)}} · {{metricNames[task[k]!.metric]}}</p>
          <strong class="amount">{{displayYuan(task[k]!.amount)}} 元</strong>
          <p v-if="task[k]!.note">说明：{{task[k]!.note}}</p>
          <GsvScreenshot v-if="task[k]!.image_url" :label="labels[k]+'凭据'" :path="task[k]!.image_url" :file="null"
            :editable="false" :disabled="busy" @readable="readable[k]=$event" />
          <a-button v-if="mode==='detail' && task[k]!.can_correct" type="link" @click="emit('correct',k)">更正{{labels[k]}}读数</a-button>
          <details v-if="task[k]!.history.length"><summary>历史版本（{{task[k]!.history.length}}）</summary>
            <button v-for="v in task[k]!.history" type="button" :key="v.revision" class="version" @click="history={side:k,revision:v.revision}">
              第 {{v.revision}} 版 · {{formatDateTime(v.at)}} · {{displayYuan(v.amount)}} 元</button>
          </details>
        </template>
        <p v-else>尚未登记</p>
      </section>
      <section v-if="historyVersion" class="prior" aria-label="历史读数">
        <h3>第 {{historyVersion.revision}} 版</h3><p>{{metricNames[historyVersion.metric]}} · {{displayYuan(historyVersion.amount)}} 元</p>
        <p v-if="historyVersion.peer_name">交接对象　{{historyVersion.peer_name}}<template v-if="historyVersion.author_name">　·　登记人 {{historyVersion.author_name}}</template></p>
        <p v-if="historyVersion.note">{{historyVersion.note}}</p>
        <GsvScreenshot v-if="historyVersion.image_url" label="历史凭据" :path="historyVersion.image_url" :file="null" :editable="false" :disabled="busy" />
      </section>
      <div v-if="mode!=='ack'" class="difference">
        <strong>待核时段差额　{{displayYuan(task.delta)}}<template v-if="task.delta!=null"> 元</template></strong>
        <p v-if="task.issue">{{task.issue}}</p>
        <p v-if="task.gsv">个人 GSV　{{displayYuan(task.gsv.amount)}} 元 · {{gsvStates[task.gsv.status]}}<template v-if="task.gsv.reason"> · {{task.gsv.reason}}</template></p>
        <p v-if="task.reviewed">实播场次 #{{task.verified_session_id}} · 本人参与段 #{{task.verified_participant_id}} · {{formatDateTime(task.reviewed_at)}} 核准</p>
      </div>
      <template v-if="mode==='review'">
        <label v-if="task.participant_options.length">实际参与段<select v-model="selected" :disabled="busy"><option disabled :value="null">选择对应的参与段</option>
          <option v-for="part in task.participant_options" :key="part.id" :value="part.id">{{task.employee_name}} · {{intervalLabel(part.joined_at,part.left_at)}} · 场次 #{{part.session_id}} / 参与段 #{{part.id}}</option></select></label>
        <p v-else>请先核对已确认的实播场次、人员和实际起止时间。</p>
      </template>
      <label v-if="disagree">{{mode==='manager'?'退回原因':'差异说明'}}<textarea v-model="note" rows="2" maxlength="240" :disabled="busy" /></label>
      <p v-if="error" class="error" role="alert">{{error}}</p>
    </div>
    <template #footer>
      <a-button :disabled="busy" @click="emit('close')">关闭</a-button>
      <a-button v-if="mode==='ack'&&!disagree" :disabled="busy||!confirmable" @click="disagree=true">有差异</a-button>
      <a-button v-if="mode==='manager'&&!disagree" :disabled="busy||!confirmable" @click="disagree=true">退回补证</a-button>
      <a-button v-if="mode!=='detail'" type="primary" :loading="busy" :disabled="!confirmable||(disagree&&!note.trim())" @click="submit">
        {{mode==='manager'?(disagree?'确认退回':'确认个人 GSV'):mode==='review'?'确认核准':disagree?'提交差异':'确认'}}
      </a-button>
    </template>
  </a-modal>
</template>
<style scoped>
.duty-record{display:grid;gap:16px}.duty-record p,.duty-record h3{margin:0}
.duty-record section{display:grid;gap:7px;border-top:1px solid var(--line);padding-top:12px;min-width:0}
.duty-record section header{display:flex;align-items:baseline;justify-content:space-between;gap:8px;flex-wrap:wrap}
.duty-record h3{font-size:1rem}.duty-record section header span,.context,.duty-record section p,.difference p{color:var(--muted)}
.amount{font-size:1.25rem;font-variant-numeric:tabular-nums}.duty-record .ant-btn-link{justify-self:start;padding-left:0}
.version{display:block;background:none;border:0;color:var(--primary);padding:6px 0;cursor:pointer;text-align:left}
.difference,.prior{background:var(--canvas);padding:12px;border-radius:6px}.duty-record label{display:grid;gap:6px}
.duty-record select,.duty-record textarea{width:100%;max-width:100%;padding:8px;font:inherit;border-radius:6px;border:1px solid #a6b2c3}.error{color:#9b4834}
.duty-record summary{cursor:pointer;color:var(--primary)}
</style>
