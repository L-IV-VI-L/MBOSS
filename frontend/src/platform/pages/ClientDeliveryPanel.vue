<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 客户月报只读服务端冻结值，办理和下载都使用所选品牌、月份与交付版本。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { formatDateTime } from '../../shared/dateTime'
import { ApiError, downloadAttachment, errorMessage, request } from '../api'
import { money } from '../financeAnalysis'
import { exceptionPath, exceptionStates, type State } from '../projectExceptions'
import { session } from '../session'

type Metric = 'target_gsv' | 'final_gsv'
type Report = {brand:string;month:string;settlement_amount:string;target_gsv?:string;final_gsv?:string;next_steps?:string}
type Preview = {report:Report;basis:string;base_revision:number}
type Receipt = {id:number;kind:'ACK'|'DISPUTE';note:string;created_at:string;exception_id?:number;exception_status?:State}
type Version = {id:number;revision:number;source_revision:number;created_at:string;report:Report;can_download:boolean;
  can_receive?:boolean;can_dispute?:boolean;receipts?:Receipt[]}
type Data = {available:boolean;may_publish?:boolean;versions?:Version[];preview?:Preview|null}
const props=defineProps<{project:number;month:string}>()
const route=useRoute()
const emit=defineEmits<{disputed:[]}>()
const base=computed(()=>'/api/pm/projects/'+props.project+'/client-deliveries/'+props.month+'/')
const labels:Record<Metric,string>={target_gsv:'GSV 目标',final_gsv:'确认 GSV'}
const data=ref<Data>(), selected=ref<number>(), loading=ref(false), error=ref(''), notice=ref('')
const writing=ref(false), formError=ref(''), draft=ref<Preview>(), receive=ref<number>()
const fields=ref<Metric[]>([]), nextSteps=ref(''), note=ref(''), kind=ref<'ACK'|'DISPUTE'>('ACK')
const current=computed(()=>data.value?.versions?.find(r=>r.id===selected.value))
const receiptVersion=computed(()=>data.value?.versions?.find(r=>r.id===receive.value))
let sequence=0, context=0, key='', lastBody=''

function closeForm(){draft.value=undefined;receive.value=undefined;formError.value='';key='';lastBody=''}
function startPublish(){if(data.value?.preview){closeForm();draft.value=data.value.preview;fields.value=[];nextSteps.value=''}}
function startReceipt(){if(current.value?.can_receive){closeForm();receive.value=current.value.id;kind.value='ACK';note.value=''}}
async function reload(reset=false){
  const ticket=++sequence
  if(reset){context++;data.value=undefined;selected.value=undefined;writing.value=false;closeForm();notice.value=''}
  error.value='';loading.value=true
  try{
    const next=await request<Data>(base.value)
    if(ticket!==sequence)return
    data.value=next
    if(!next.versions?.some(r=>r.id===selected.value)){
      const receiptId=Number(route.query.client_receipt)
      selected.value=next.versions?.find(r=>r.receipts?.some(receipt=>receipt.id===receiptId))?.id || next.versions?.[0]?.id
    }
    // 后台核验保留填写中的说明；失去办理或原单读取权时立即收起相应表单。
    const openReport=draft.value?.report
    const lostMetric=openReport && (Object.keys(labels) as Metric[]).some(metric=>
      openReport[metric]!==undefined && next.preview?.report[metric]===undefined)
    const lostReceipt=receive.value && (!receiptVersion.value?.can_receive ||
       (kind.value==='DISPUTE'&&!receiptVersion.value.can_dispute))
    if((draft.value && (!next.preview||lostMetric)) || lostReceipt){
      closeForm();notice.value='来源或办理权限已变化，请核对当前可用的版本和动作。'
    }
  }catch(e){
    if(ticket!==sequence)return
    if(e instanceof ApiError && [401,403].includes(e.status)){data.value=undefined;closeForm()}
    error.value=errorMessage(e)
  }finally{if(ticket===sequence)loading.value=false}
}
function focus(){if(!writing.value && !document.hidden)void reload()}
watch([base,()=>session.user?.id],()=>void reload(true),{immediate:true})
onMounted(()=>window.addEventListener('focus',focus))
onBeforeUnmount(()=>{sequence++;context++;window.removeEventListener('focus',focus)})

async function save(){
  if(writing.value)return
  let path:string, payload:object
  const id=context, isDispute=!!receive.value && kind.value==='DISPUTE'
  if(draft.value){
    if(!nextSteps.value.trim()){formError.value='请填写交付给客户的下月动作。';return}
    path=base.value+'publish/'
    payload={next_steps:nextSteps.value.trim(),fields:fields.value,base_revision:draft.value.base_revision,basis:draft.value.basis}
  }else if(receive.value){
    if(!note.value.trim()){formError.value='请填写回执渠道、依据或异议内容。';return}
    path=base.value+receive.value+'/receipts/';payload={kind:kind.value,note:note.value.trim()}
  }else return
  const body=path+JSON.stringify(payload)
  if(lastBody!==body){key=crypto.randomUUID();lastBody=body}
  writing.value=true;formError.value='';notice.value=''
  try{
    const saved=await request<{id:number}>(path,'POST',payload,key)
    if(id!==context)return
    if(draft.value)selected.value=saved.id
    notice.value=draft.value?'客户月报已生成，可下载交付。':isDispute?'已登记客户异议并生成待分派异常。':'已登记客户回执。'
    closeForm();await reload()
    if(isDispute)emit('disputed')
  }catch(e){
    if(id!==context)return
    formError.value=e instanceof ApiError && e.status===400?'交付来源、版本或提交内容有变化，请核对最新数据及已生成的月报。':errorMessage(e)
    if(e instanceof ApiError && [400,401,403].includes(e.status))await reload()
  }finally{if(id===context)writing.value=false}
}
async function download(row:Version){
  const id=context
  try{await downloadAttachment(base.value+row.id+'/download/','客户月报.txt','text/plain')}
  catch(e){if(id===context){error.value=errorMessage(e);if(e instanceof ApiError&&e.status===403)await reload()}}
}
</script>
<template>
  <section v-if="data?.available || error || (loading&&!data)" id="client-deliveries" class="client-delivery" aria-label="客户交付与回执">
    <header><h3>客户交付与回执</h3><a-button v-if="data?.preview" @click="startPublish">{{data.versions?.length?'生成新版月报':'生成客户月报'}}</a-button></header>
    <a-alert v-if="error" type="warning" :message="error" show-icon><template #action><a-button size="small" @click="reload()">重试</a-button></template></a-alert>
    <p v-if="notice" role="status">{{notice}}</p>
    <a-skeleton v-if="loading&&!data" :paragraph="{rows:2}"/>
    <template v-if="data?.available">
      <p v-if="data.may_publish&&!data.preview" class="muted">月结依据待复核，完成核对后可生成客户月报。</p>
      <p v-if="!current" class="muted">本月尚无可查看的客户交付版本。</p>
      <template v-else>
        <div class="version-line"><label>交付版本 <select v-model="selected" aria-label="交付版本">
          <option v-for="row in data.versions" :key="row.id" :value="row.id">V{{row.revision}} · {{formatDateTime(row.created_at)}}</option>
        </select></label><span class="muted">来源月结 V{{current.source_revision}}</span>
          <a-button v-if="current.can_download" @click="download(current)">下载客户月报</a-button>
          <a-button v-if="current.can_receive" @click="startReceipt">登记回执</a-button></div>
        <dl><dt>最终结款额</dt><dd>{{money(current.report.settlement_amount)}} 元</dd>
          <template v-for="(label,metric) in labels" :key="metric"><template v-if="current.report[metric]!==undefined">
            <dt>{{label}}</dt><dd>{{money(current.report[metric])}} 元</dd>
          </template></template>
          <dt>下月动作</dt><dd class="note">{{current.report.next_steps}}</dd></dl>
        <template v-if="current.receipts"><h4>本版回执</h4>
          <p v-if="!current.receipts.length" class="muted">客户确认或提出异议后，可在本版本登记回执。</p>
          <div v-for="r in current.receipts" :key="r.id" class="receipt-row"><div><strong>{{r.kind==='ACK'?'客户已确认':'客户提出异议'}}</strong>
            <time>{{formatDateTime(r.created_at)}}</time><p class="note">{{r.note}}</p></div>
            <router-link v-if="r.exception_id" :to="{path:exceptionPath,query:{project_id:String(project),month,period_month:month,from_month_workspace:'1',exception_id:String(r.exception_id)}}">
              查看异常<template v-if="r.exception_status"> · {{exceptionStates[r.exception_status]}}</template>
            </router-link></div>
        </template>
      </template>
    </template>
    <a-modal v-if="draft || receive" open :title="draft?'生成客户月报':'登记 V'+receiptVersion?.revision+' 回执'" :width="560"
      :mask-closable="false" :closable="!writing" :keyboard="!writing" @cancel="closeForm">
      <form id="delivery-form" @submit.prevent="save">
        <template v-if="draft">
          <p><strong>{{draft.report.brand}} · {{draft.report.month}}</strong></p>
          <p>最终结款额 {{money(draft.report.settlement_amount)}} 元</p>
          <fieldset v-if="Object.keys(labels).some(k=>draft?.report[k as Metric]!==undefined)"><legend>本次约定展示的指标</legend>
            <template v-for="(label,metric) in labels" :key="metric"><label v-if="draft.report[metric]!==undefined" class="check">
              <input v-model="fields" type="checkbox" :value="metric"> {{label}} · {{money(draft.report[metric])}} 元
            </label></template></fieldset>
          <label>下月动作（客户可见，必填）<textarea v-model="nextSteps" required maxlength="1200" rows="3"/></label>
          <p v-if="data?.preview?.basis!==draft.basis || data?.preview?.base_revision!==draft.base_revision" role="status">月报依据已有更新，请关闭后重新预览。</p>
        </template>
        <template v-else><label>回执类型<select v-model="kind"><option value="ACK">客户已确认</option><option v-if="receiptVersion?.can_dispute" value="DISPUTE">客户提出异议，转项目异常</option></select></label>
          <label>回执依据或异议内容（必填）<textarea v-model="note" required maxlength="2000" rows="3" placeholder="填写渠道、客户回复或需核对的事项"/></label></template>
        <a-alert v-if="formError" type="error" :message="formError" show-icon/>
      </form>
      <template #footer><a-button :disabled="writing" @click="closeForm">取消</a-button>
        <a-button type="primary" html-type="submit" form="delivery-form" :loading="writing"
          :disabled="!!draft && (!data?.preview || data.preview.basis!==draft.basis || data.preview.base_revision!==draft.base_revision)">
          {{draft?'生成客户月报':'保存回执'}}</a-button></template>
    </a-modal>
  </section>
</template>
<style scoped>
.client-delivery{min-width:0;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-card);padding:var(--space-5)}
header,.version-line,.receipt-row{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-3)}
header{justify-content:space-between}h3,h4,p,dl,dd{margin:0}h3{font-size:var(--el-font-size-medium)}h4{font-size:var(--el-font-size-base)}
.muted,time,dt{color:var(--muted)}select,textarea{max-width:100%;font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--el-border-color);border-radius:var(--radius-md);padding:var(--space-2)}
dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:var(--space-2) var(--space-4);padding-block:var(--space-3);border-block:1px solid var(--line)}
dd{font-variant-numeric:tabular-nums}.note{white-space:pre-wrap;overflow-wrap:anywhere}.receipt-row{justify-content:space-between;border-top:1px solid var(--line);padding-top:var(--space-2)}
.client-delivery>*+*,#delivery-form>*+*{margin-top:var(--space-3)}time{margin-left:var(--space-3);font-size:var(--el-font-size-small)}#delivery-form label{display:grid;gap:var(--space-1)}
#delivery-form fieldset{border:1px solid var(--line);border-radius:var(--radius-md);padding:var(--space-2)}#delivery-form .check{display:flex;align-items:center}
@media(max-width:700px){.client-delivery{padding:var(--space-3)}.version-line label{width:100%}}
</style>
