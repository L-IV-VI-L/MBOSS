<script setup lang="ts">
/** 项目经理提报转部门，审批人先核对转出、转入、日期和原因，再明确确认。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, ApiError, errorMessage, request } from './api'
import { display } from './businessResources'

const props=defineProps<{projectId:number}>()
const emit=defineEmits<{changed:[]}>()
type Action='propose_transfer'|'approve_transfer'|'reject_transfer'
type Row={transfer_id:number;transfer_status:string;transfer_from?:string;transfer_to?:string;transfer_reason?:string;
  transfer_effective_on?:string;transfer_review_note?:string;transfer_reviewed_at?:string;transfer_applied_at?:string}
type Panel={results:Row[];active:Row|null;count:number;actions:Action[];project:{department_id?:number;expected_revision_no?:number}}
const labels:Record<Action,string>={propose_transfer:'提报转部门',approve_transfer:'通过转部门',reject_transfer:'驳回转部门'}
const statuses:Record<string,string>={PENDING:'待复核',APPROVED:'已批准，待生效',APPLIED:'已生效',REJECTED:'已驳回',LAPSED:'生效条件已变化'}
const path='/api/pm/projects/'+props.projectId+'/department-transfers/'
const panel=ref<Panel>(), page=ref(1), loading=ref(false), busy=ref(false), error=ref(''), formError=ref('')
const mode=ref<Action>(), to=ref<number>(), date=ref(''), reason=ref(''), loadingChoices=ref(false)
const options=ref<{value:number;label:string}[]>([])
let seq=0, formSeq=0,alive=true, revision:number|undefined, original:number|undefined, last='', key=''
const enabled=computed(()=>!!mode.value && !busy.value && !loading.value && !!panel.value?.actions.includes(mode.value)
  && (mode.value==='approve_transfer' || !!reason.value.trim()) && (mode.value!=='propose_transfer' || !!to.value && !!date.value))
function close(){
  ++formSeq; mode.value=undefined;formError.value='';to.value=undefined;date.value='';reason.value='';options.value=[]
  last='';key='';loadingChoices.value=false
}
async function read(next=page.value){
  const token=++seq;loading.value=true;error.value=''
  try{
    const result=await request<Panel>(path+'?page='+next+'&page_size=5')
    if(token!==seq) return
    panel.value=result;page.value=next
    if(mode.value && (!result.actions.includes(mode.value) || (mode.value==='propose_transfer'
      ? revision!==result.project.expected_revision_no : original!==result.active?.transfer_id))) close()
  }catch(err){if(token===seq){panel.value=undefined;close();error.value=errorMessage(err)}}
  finally{if(token===seq)loading.value=false}
}
async function open(action:Action){
  close();mode.value=action;revision=panel.value?.project.expected_revision_no;original=panel.value?.active?.transfer_id
  if(action!=='propose_transfer') return
  const token=formSeq
  loadingChoices.value=true
  try{
    const rows=await allPages<{id:number;name?:string;is_active?:boolean}>('/api/hr/departments/')
    if(token===formSeq) options.value=rows.filter(row=>row.id!==panel.value?.project.department_id &&
      row.is_active!==false && row.name && row.name!=='***').map(row=>({value:row.id,label:row.name!}))
  }catch(err){if(token===formSeq)formError.value=errorMessage(err)}
  finally{if(token===formSeq)loadingChoices.value=false}
}
async function save(){
  const action=mode.value
  if(!action || !enabled.value) return
  const data=action==='propose_transfer'?{target_department_id:to.value,transfer_effective_on:date.value,
    transfer_reason:reason.value.trim(),expected_revision_no:revision}:action==='reject_transfer'
    ? {transfer_id:original,transfer_review_note:reason.value.trim()}:{transfer_id:original}
  if(action==='propose_transfer' && last!==JSON.stringify(data)){last=JSON.stringify(data);key=crypto.randomUUID()}
  busy.value=true;formError.value=''
  try{
    await request(path+action+'/','POST',data,action==='propose_transfer'?key:undefined)
    if(!alive)return
    message.success(action==='propose_transfer'?'已提报转部门':action==='approve_transfer'?'已批准转部门':'已驳回转部门')
    close()
    if(action==='approve_transfer') emit('changed')
    else await read(1)
  }catch(err){
    if(!alive)return
    formError.value=errorMessage(err)
    if(err instanceof ApiError && [400,403,409].includes(err.status)) await read()
  }finally{busy.value=false}
}
function focus(){if(!busy.value)void read()}
onMounted(()=>{void read();window.addEventListener('focus',focus)})
onBeforeUnmount(()=>{alive=false;++seq;++formSeq;window.removeEventListener('focus',focus)})
</script>
<template>
  <section class="transfer" aria-label="项目转部门">
    <header><h3>部门变更记录</h3><a-button v-if="panel?.actions.includes('propose_transfer')" type="primary" @click="open('propose_transfer')">提报转部门</a-button></header>
    <p v-if="loading && !panel" role="status">正在读取部门变更…</p>
    <a-alert v-if="error" type="error" role="alert" :message="error"><template #action><a-button @click="read()">重试</a-button></template></a-alert>
    <template v-if="panel">
      <div v-if="panel.active" class="active"><strong>{{statuses[panel.active.transfer_status]}}</strong>
        <p>{{panel.active.transfer_from}} → {{panel.active.transfer_to}}<span v-if="panel.active.transfer_effective_on"> · {{panel.active.transfer_effective_on}} 生效</span></p>
        <p v-if="panel.active.transfer_reason">{{panel.active.transfer_reason}}</p>
        <a-space wrap><a-button v-if="panel.actions.includes('approve_transfer')" type="primary" @click="open('approve_transfer')">通过转部门</a-button>
          <a-button v-if="panel.actions.includes('reject_transfer')" @click="open('reject_transfer')">驳回转部门</a-button></a-space>
      </div>
      <p v-if="!panel.count">暂无部门变更记录。</p>
      <ul v-else><li v-for="row in panel.results" :key="row.transfer_id">
        <strong>{{statuses[row.transfer_status]}}</strong> {{row.transfer_from}} → {{row.transfer_to}}
        <div v-if="row.transfer_effective_on">指定生效日 · {{row.transfer_effective_on}}</div>
        <div v-if="row.transfer_reason">变更原因 · {{row.transfer_reason}}</div><div v-if="row.transfer_review_note">复核说明 · {{row.transfer_review_note}}</div>
        <small v-if="row.transfer_reviewed_at">复核于 {{display('transfer_reviewed_at',row.transfer_reviewed_at)}}</small>
      </li></ul>
      <a-pagination v-if="panel.count>5" :current="page" :page-size="5" :total="panel.count" size="small" :show-size-changer="false" @change="read" />
    </template>
    <a-modal :open="!!mode" :title="mode?labels[mode]:''" :ok-text="mode==='propose_transfer'?'提交提报':mode==='approve_transfer'?'确认通过':'确认驳回'"
      cancel-text="取消" :ok-button-props="{disabled:!enabled}" :confirm-loading="busy" :cancel-button-props="{disabled:busy}" :closable="!busy" :keyboard="!busy"
      :mask-closable="false" @ok="save" @cancel="close">
      <a-alert v-if="formError" type="error" :message="formError" role="alert"/>
      <a-form v-if="mode" layout="vertical" @submit.prevent="save">
        <template v-if="mode==='propose_transfer'">
          <a-form-item label="转入部门" html-for="transfer-dept" required><a-select id="transfer-dept" v-model:value="to" :options="options" show-search
            option-filter-prop="label" :disabled="busy || loadingChoices" :loading="loadingChoices" placeholder="选择转入部门" /></a-form-item>
          <a-form-item label="指定生效日" html-for="transfer-date" required><a-input id="transfer-date" v-model:value="date" type="date" :disabled="busy"/></a-form-item>
        </template>
        <template v-else-if="panel?.active"><p>{{panel.active.transfer_from}} → {{panel.active.transfer_to}} · {{panel.active.transfer_effective_on}} 生效</p>
          <p>变更原因 · {{panel.active.transfer_reason}}</p></template>
        <a-form-item v-if="mode!=='approve_transfer'" :label="mode==='propose_transfer'?'变更原因':'驳回原因'" html-for="transfer-note" required>
          <a-textarea id="transfer-note" v-model:value="reason" :rows="3" :maxlength="4000" :disabled="busy"/>
        </a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>
<style scoped>
.transfer{overflow-wrap:anywhere}.transfer header{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.transfer h3{margin:0}.transfer ul{list-style:none;margin:0;padding:0}.transfer li,.active{padding-block:12px;border-bottom:1px solid var(--line)}
.transfer small{color:var(--muted)}.transfer p,.transfer li div{white-space:pre-wrap}
</style>
