<script setup lang="ts">
import { computed,onMounted,onUnmounted,ref } from 'vue'
import { message } from 'ant-design-vue'
import { allPages,ApiError,errorMessage,request } from './api'
import type { Page } from '../shared/types'

const props=defineProps<{shift:number;label:string;syncRelease?:boolean}>()
const emit=defineEmits<{close:[];saved:[]}>()
type Slot='host_id'|'second_host_id'|'control_id'
type Original={employee_id:number;field:Slot;full_name?:string}
type Candidate={employee_id:number;full_name?:string;employee_no?:string}
const roles:Record<Slot,string>={host_id:'主播',second_host_id:'第二主播',control_id:'场控'}
const roster=ref<Original[]>([]), candidates=ref<Candidate[]>([]), version=ref<number>()
const selected=ref(''), replacement=ref<number>(), reason=ref('')
const loading=ref(false), saving=ref(false), error=ref('')
let generation=0
const path='/api/pm/shifts/'+props.shift+'/replace_person/'
const key=(p:Original)=>p.field+'-'+p.employee_id
const current=computed(()=>roster.value.find(p=>key(p)===selected.value))
function name(p:Candidate) {return p.full_name || p.employee_no || '员工 #'+p.employee_id}

async function loadRoster() {
  const ticket=++generation
  loading.value=true; error.value=''
  try{
    const data=await request<{base_revision_no:number;crew:Original[]}>(path)
    if(ticket!==generation) return
    version.value=data.base_revision_no; roster.value=data.crew
    selected.value=data.crew.length===1 ? key(data.crew[0]!) : ''
    if(selected.value) await loadCandidates()
  } catch(e){if(ticket===generation) error.value=errorMessage(e)}
  finally{if(ticket===generation) loading.value=false}
}
async function loadCandidates() {
  const ticket=++generation, old=current.value
  replacement.value=undefined; candidates.value=[]; error.value=''; loading.value=!!old
  if(!old) return
  try{
    const query=new URLSearchParams({field:old.field,previous_employee_id:String(old.employee_id),page_size:'100'})
    const first=await request<Page<Candidate>>(path+'?'+query)
    const items=await allPages(path,first)
    if(ticket===generation) candidates.value=items
  }catch(e){if(ticket===generation) error.value=errorMessage(e)}
  finally{if(ticket===generation) loading.value=false}
}
async function submit() {
  const old=current.value
  if(!old || !replacement.value || !reason.value.trim() || !version.value || saving.value || loading.value) return
  saving.value=true; error.value=''
  try {
    await request(props.syncRelease?'/api/pm/shifts/'+props.shift+'/replace-and-publish/':path,'POST',{base_revision_no:version.value,previous_employee_id:old.employee_id,
      [old.field]:replacement.value,change_reason:reason.value.trim()})
    message.success('换人申请已提交，待另一名审核人复核')
    emit('saved')
  } catch(e){
    if(e instanceof ApiError && e.status===409){
      await loadRoster()
      if(!error.value) error.value='班次或人员可用情况已变化，请重新选择接替人员。'
    } else error.value=errorMessage(e)
  }finally{saving.value=false}
}
onMounted(loadRoster)
onUnmounted(()=>{++generation})
</script>

<template>
  <a-modal open title="更换班次人员" :width="500" :mask-closable="false" :closable="!saving" :keyboard="!saving"
    ok-text="提交换人申请" cancel-text="取消" :confirm-loading="saving"
    :ok-button-props="{disabled:loading || !replacement || !reason.trim() || !version}" @ok="submit" @cancel="emit('close')">
    <p>{{label}}</p>
    <div class="crew-change">
      <label>原排班人员<select v-model="selected" :disabled="saving || !roster.length" @change="loadCandidates">
        <option value="">选择要更换的人员</option><option v-for="p in roster" :key="key(p)" :value="key(p)">{{roles[p.field]}} · {{name(p)}}</option></select></label>
      <label>接替人员<select v-model="replacement" :disabled="saving || loading || !candidates.length">
        <option :value="undefined">选择同一直播间、岗位的人员</option>
        <option v-for="p in candidates" :key="p.employee_id" :value="p.employee_id">{{name(p)}}<template v-if="p.full_name && p.employee_no"> · {{p.employee_no}}</template></option></select></label>
      <p v-if="loading" role="status">正在核对班次人员…</p>
      <p v-else-if="!error && !roster.length" role="status">当前账号没有可更换的原排班人员。</p>
      <p v-else-if="!error && current && !candidates.length" role="status">这个直播间没有其他覆盖整班且无排班冲突的同岗位人员。</p>
      <label>换人原因<textarea v-model="reason" rows="2" maxlength="4000" :disabled="saving" /></label>
      <p v-if="syncRelease">另一人复核通过后，自动发布本班并同步到场次登记。换主播后，场控需重新核对已填金额。换场控后由接班人重新填写。</p>
      <p v-else>审核人核对原人与接替人。通过后，可在「发布记录」重发该班。</p>
      <a-alert v-if="error" type="error" role="alert" :message="error" />
    </div>
  </a-modal>
</template>

<style scoped>
.crew-change,.crew-change label{display:grid;gap:5px;min-width:0}.crew-change{gap:14px}
.crew-change textarea,.crew-change select{width:100%;min-width:0;min-height:38px;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--surface);color:inherit;font:inherit}
.crew-change p{margin:0;color:var(--muted)}@media(max-width:600px){.crew-change select{min-height:44px}}
</style>
