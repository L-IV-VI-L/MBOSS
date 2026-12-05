<script setup lang="ts">
/** 班次登记只选择实际参与段。复核人先核对事实、凭据及最新累计，再办理本版。 */
import {computed, ref} from 'vue'
import {message} from 'ant-design-vue'
import {errorMessage, request} from './api'

const props=defineProps<{detail?:Record<string,any>}>()
const emit=defineEmits<{saved:[id:number];original:[id:number]}>()
type Option={id:number; label:string; business_date:string; joined_at:string; left_at:string}
const actions:Record<string,string>={WARNING:'警告',STOP_STREAM:'停播',REMOVE_LINK:'下链接',CANCEL_PERFORMANCE:'取消业绩',TARGETED:'专项处理'}
const path='/api/pm/violations/'
const visible=ref(false), mode=ref<'entry'|'revise'|'confirm'|'return'>('entry')
const waiting=ref(false), loading=ref(false), error=ref(''), when=ref(''), options=ref<Option[]>([])
const draft=ref({person:'',occurred:'',point:'',count:1,action:'WARNING',minutes:10,description:'',source:'',reason:''})
const person=computed(()=>options.value.find(item=>String(item.id)===draft.value.person))
const isReview=computed(()=>mode.value==='confirm'||mode.value==='return')
const heading=computed(()=>({entry:'登记班次违规',revise:'更正违规原单',confirm:'确认违规原单',return:'退回违规原单'})[mode.value])
let generation=0, key=''
function localTime(value:string|Date) {
  return new Date(value).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}).replace(' ','T').slice(0,19)
}
function choose() {
  if (person.value) draft.value.occurred=localTime(person.value.joined_at)
}
async function loadOptions() {
  const token=++generation
  const saved=mode.value==='revise' ? props.detail : undefined
  options.value=[]; draft.value.person=''; error.value=''
  if (!when.value) {loading.value=false;return}
  loading.value=true
  try {
    const params=new URLSearchParams({business_date:when.value})
    if (saved) params.set('prior',String(saved.id))
    const result=await request<{participants:Option[]}>(path+'participants/?'+params)
    if (token!==generation) return
    options.value=result.participants
    const selected=result.participants.find(p=>p.id===saved?.participant_id) ?? (result.participants.length===1 ? result.participants[0]:undefined)
    if (selected) {
      draft.value.person=String(selected.id)
      draft.value.occurred=localTime(saved?.occurred_at ?? selected.joined_at)
    }
  } catch(e){if(token===generation) error.value=errorMessage(e)}
  finally {if(token===generation) loading.value=false}
}
function open(next:typeof mode.value) {
  mode.value=next; error.value=''; visible.value=true
  const row=props.detail
  key=Array.from(crypto.getRandomValues(new Uint32Array(4)),n=>n.toString(16).padStart(8,'0')).join('')
  draft.value={person:'',occurred:'',point:row?.assessment_point??'',count:row?.occurrence_count??1,
    action:row?.action_code??'WARNING',minutes:row?.stop_duration_minutes??10,description:row?.description??'',
    source:row?.source_reference??'',reason:''}
  if(!isReview.value) {when.value=row?.business_date??localTime(new Date()).slice(0,10);void loadOptions()}
}
async function save() {
  if(waiting.value) return
  const row=props.detail, form=draft.value
  error.value=''
  if(isReview.value && !form.reason.trim()) {error.value='请填写复核意见。';return}
  if(!isReview.value) {
    if(!person.value || !form.occurred || !form.point.trim() || !form.description.trim() || !form.source.trim()
      || !Number.isInteger(form.count) || form.count<1 || (form.action==='STOP_STREAM' && (!Number.isInteger(form.minutes)||form.minutes<1))
      || (mode.value==='revise' && !form.reason.trim())) {error.value='请核对责任人、次数、发生时间和凭据，填写所有必填项。';return}
    const stamp=Date.parse(form.occurred+'+08:00')
    if(!Number.isFinite(stamp)||stamp<Date.parse(person.value.joined_at)||stamp>=Date.parse(person.value.left_at)) {
      error.value='发生时间应在选择的实际参与段内，早于离场时间。';return
    }
  }
  waiting.value=true
  try {
    let id:number
    if(isReview.value) {
      await request(path+row!.id+'/review/','POST',{decision:mode.value,review_note:form.reason,expected:row!.review_basis})
      id=row!.id
    } else {
      const body={participant_id:Number(form.person),occurred_at:form.occurred+'+08:00',occurrence_count:form.count,
        assessment_point:form.point,description:form.description,action_code:form.action,
        stop_duration_minutes:form.action==='STOP_STREAM'?form.minutes:null,source_reference:form.source,
        ...(mode.value==='revise'?{correction_reason:form.reason}:{})}
      const result=await request<{id:number}>(mode.value==='revise'?path+row!.id+'/revise/':path+'register/','POST',body,key)
      id=result.id
    }
    visible.value=false;message.success(isReview.value?'已保存复核结果':'已提交，等待另一人复核');emit('saved',id)
  } catch(e){error.value=errorMessage(e)+(isReview.value?' 请重开原单核对最新累计。':'')}
  finally {waiting.value=false}
}
</script>
<template>
  <a-button v-if="!detail" type="primary" @click="open('entry')">登记班次违规</a-button>
  <section v-else-if="detail.rule_basis || detail.review_basis || detail.can_revise_violation" class="violation-basis">
    <p v-if="detail.rule_basis">采用规则 V{{detail.rule_basis.revision_no}} · 同人同考核点跨项目累计 {{detail.rule_basis.window_days}} 个自然日，
      满 {{detail.rule_basis.repeat_count}} 次警告按二级。停播满 {{detail.rule_basis.major_stop_minutes}} 分钟起评五级，
      恰好 {{detail.rule_basis.long_stop_days}} 天按 {{detail.rule_basis.boundary_level}} 级，超过按六级。</p>
    <a-space wrap>
      <a-button v-if="detail.review_basis" type="primary" @click="open('confirm')">确认违规原单</a-button>
      <a-button v-if="detail.review_basis" @click="open('return')">退回违规原单</a-button>
      <a-button v-if="detail.can_revise_violation" @click="open('revise')">更正违规原单</a-button>
      <a-button v-if="detail.supersedes_id" @click="emit('original',detail.supersedes_id)">查看上一版原单</a-button>
    </a-space>
  </section>
  <a-modal v-model:open="visible" :title="heading" width="min(540px, 96vw)" :footer="null"
    :closable="!waiting" :mask-closable="!waiting" :keyboard="!waiting" destroy-on-close>
    <form class="violation-form" @submit.prevent="save">
      <template v-if="isReview && detail">
        <dl class="record-fields">
          <dt>责任人</dt><dd>{{detail.participant_label}}</dd>
          <dt>发生时间</dt><dd>{{localTime(detail.occurred_at).replace('T',' ')}}</dd>
          <dt>考核点</dt><dd>{{detail.assessment_point}}</dd>
          <dt>事实与凭据</dt><dd>{{detail.description}} · {{detail.source_reference}}</dd>
          <dt>实际处理</dt><dd>{{actions[detail.action_code]}}{{detail.stop_duration_minutes?' · '+detail.stop_duration_minutes+' 分钟':''}}</dd>
          <dt>本次 / 累计</dt><dd>{{detail.occurrence_count}} 次 / {{detail.review_basis?.count}} 次</dd>
          <dt>复核等级</dt><dd>{{detail.review_basis?.level}} 级 · 规则 V{{detail.rule_basis?.revision_no}}</dd>
        </dl>
        <label>复核意见<textarea v-model="draft.reason" maxlength="1000" required rows="2"/></label>
      </template>
      <template v-else>
        <label>班次业务日<input v-model="when" type="date" required :disabled="mode==='revise'" @change="loadOptions"></label>
        <label>责任人（实际参与人）<select v-model="draft.person" required @change="choose">
          <option value="">{{loading?'正在查找参与段':'选择班次和人员'}}</option>
          <option v-for="item in options" :key="item.id" :value="String(item.id)">{{item.label}} · {{localTime(item.joined_at).slice(11,16)}}–{{localTime(item.left_at).slice(11,16)}}</option>
        </select></label>
        <small v-if="!loading && !options.length">该业务日没有可登记的已确认实播参与段。</small>
        <div class="violation-pair"><label>发生时间（北京时间）<input v-model="draft.occurred" type="datetime-local" step="1" required></label>
          <label>本次违规次数<input v-model.number="draft.count" type="number" min="1" max="2147483647" step="1" required></label></div>
        <label>考核点<input v-model.trim="draft.point" maxlength="128" required></label>
        <div class="violation-pair"><label>实际处理<select v-model="draft.action"><option v-for="(label,code) in actions" :key="code" :value="code">{{label}}</option></select></label>
          <label v-if="draft.action==='STOP_STREAM'">停播分钟数<input v-model.number="draft.minutes" type="number" min="1" required></label></div>
        <label>事实说明<textarea v-model.trim="draft.description" maxlength="4000" required rows="2"/></label>
        <label>原始凭据<input v-model.trim="draft.source" maxlength="255" required placeholder="例如平台通知编号"></label>
        <small>累计采用本人在各项目同一考核点已确认且有次数的记录。工资或业绩处置由 HR 另行办理。</small>
        <label v-if="mode==='revise'">更正原因<input v-model.trim="draft.reason" maxlength="1000" required></label>
      </template>
      <p v-if="error" class="error" role="alert">{{error}}</p>
      <div class="violation-buttons"><a-button :disabled="waiting" @click="visible=false">取消</a-button>
        <a-button html-type="submit" type="primary" :loading="waiting" :disabled="!isReview && (!person || loading)">{{isReview?heading:'提交复核'}}</a-button></div>
    </form>
  </a-modal>
</template>
<style scoped>
.violation-basis{margin-top:16px}.violation-basis p,.violation-form small{color:var(--text-secondary,#596579)}
.violation-form,.violation-form label{display:grid;gap:6px}.violation-form{gap:12px}
.violation-form :is(input,select,textarea){width:100%;min-width:0;border:1px solid #cbd2dc;border-radius:6px;padding:6px 9px;font:inherit;background:white}
.violation-pair{display:grid;grid-template-columns:3fr 2fr;gap:12px}.violation-buttons{display:flex;gap:8px;justify-content:flex-end}
.violation-form dd{overflow-wrap:anywhere}.error{color:#a32325}@media(max-width:480px){.violation-pair{grid-template-columns:minmax(0,1fr)}}
</style>
