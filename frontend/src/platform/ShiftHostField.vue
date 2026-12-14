<script setup lang="ts">
/** 按房间和完整计划时段读取可选主播，条件变化时清除过期选择。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, errorMessage, request } from './api'
import type { Page } from '../shared/types'
import LedgerField from './LedgerField.vue'

const props=defineProps<{field:'host_id'|'second_host_id'|'control_id';roomId?:number;businessDate?:string;
  start?:string;end?:string;modelValue?:number;disabled?:boolean;excludeId?:number;refreshKey?:number;location?:string}>()
const roleName=computed(()=>props.field==='control_id' ? '场控' : '主播')
const emit=defineEmits<{'update:modelValue':[id:number|undefined];bound:[]}>()
type Person = {employee_id:number;full_name?:string;employee_no?:string;hired_on?:string}
const labelOf=(row:Person)=>[row.full_name,row.employee_no].filter(Boolean).join(' · ') || '员工 #'+row.employee_id
const canBind=ref(false), bindUntil=ref<string|null>(null), dialog=ref(false)
const pending=ref(false), binding=ref(false), bindingError=ref(''), employeeId=ref<number>()
const employees=ref<{value:number;label:string}[]>([])
const choices=ref<{value:number;label:string}[]>([]), loading=ref(false), error=ref('')
const valid = computed(()=>!!props.roomId && !!props.businessDate && !!props.start && !!props.end &&
  props.start.slice(0,10)===props.businessDate && props.end>props.start)
let revision=0
async function load(preserve=false) {
  const ticket=++revision
  canBind.value=false
  choices.value=[];error.value='';loading.value=false
  if(!preserve && props.modelValue!==undefined) emit('update:modelValue',undefined)
  if(!valid.value) return
  loading.value=true
  try {
    const path='/api/pm/shifts/host-options/'
    const query=new URLSearchParams({field:props.field,project_room_id:String(props.roomId),business_date:props.businessDate!,
      planned_start_at:props.start!+'+08:00',planned_end_at:props.end!+'+08:00',page_size:'100'})
    const first=await request<Page<Person> & {can_bind?:boolean;bind_until?:string|null}>(path+'?'+query)
    const people=await allPages<Person>(path,first)
    if(ticket===revision) {
      canBind.value=first.can_bind===true
      bindUntil.value=first.bind_until ?? null
      choices.value=people.map(row=>({value:row.employee_id,label:labelOf(row)}))
      if(preserve && !choices.value.some(p=>p.value===props.modelValue)) emit('update:modelValue',undefined)
    }
  } catch(reason) {if(ticket===revision) error.value=errorMessage(reason)}
  finally {if(ticket===revision) loading.value=false}
}
async function openBinding() {
  const ticket=revision
  dialog.value=true; pending.value=true; bindingError.value=''; employeeId.value=undefined; employees.value=[]
  try {
    const people=await allPages<Person>('/api/hr/employees/')
    const existing=new Set(choices.value.map(item=>item.value))
    if(ticket!==revision) return
    employees.value=people.filter(person=>Number.isSafeInteger(person.employee_id) && !existing.has(person.employee_id)
      && (!person.hired_on || person.hired_on<=props.businessDate!))
      .map(person=>({value:person.employee_id,label:labelOf(person)}))
  } catch(reason) {if(ticket===revision) bindingError.value=errorMessage(reason)}
  finally {if(ticket===revision) pending.value=false}
}
async function bind() {
  const id=employeeId.value, ticket=revision
  if(!id || !canBind.value || binding.value || !valid.value) return
  binding.value=true;bindingError.value=''
  try {
    // 快捷关联是独立的成员变更，只有复查整段排班仍可用时才自动带入。
    await request('/api/pm/members/','POST',{project_room_id:props.roomId,employee_id:id,
      role_code:props.field==='control_id' ? 'CONTROL' : 'HOST',valid_from:props.businessDate,
      ...(bindUntil.value ? {valid_to:bindUntil.value} : {})})
    if(ticket!==revision) return
    dialog.value=false
    if(props.field==='host_id') emit('bound')
    await load(true)
    if(revision!==ticket+1) return
    if(choices.value.some(p=>p.value===id)) {
      emit('update:modelValue',id)
      message.success('已关联并选中'+roleName.value)
    } else message.warning('关联已保存，但当前时段仍不可选。请核对员工任职日期和成员有效期。')
  } catch(reason) {
    if(ticket===revision) bindingError.value=errorMessage(reason,'关联未完成。请在项目人员中核对已有角色、重叠日期和直播间有效期。')
  } finally {binding.value=false}
}
watch(()=>[props.roomId,props.businessDate,props.start,props.end],()=>{
  dialog.value=false; void load()
},{immediate:true})
watch(()=>props.refreshKey,()=>{if(props.field==='second_host_id') void load(true)})
watch(()=>props.excludeId,id=>{if(id!==undefined && id===props.modelValue) emit('update:modelValue',undefined)})
onBeforeUnmount(()=>{++revision})
</script>
<template>
  <div class="shift-host-field">
    <LedgerField :field="field" :input-id="'business-'+field" :model-value="modelValue" :choices="choices.filter(p=>p.value!==excludeId)"
      :disabled="disabled || !valid || loading || !choices.length" :required="field==='host_id'" @update:model-value="emit('update:modelValue',$event)" />
    <p v-if="error" role="alert">{{error}} <a-button type="link" @click="load()">重试</a-button></p>
    <p v-else-if="!valid && field==='host_id'">先选择直播间、业务日及计划起止时间。</p>
    <p v-else-if="valid && loading" role="status">正在查询可选{{roleName}}…</p>
    <div v-else-if="valid && field!=='second_host_id'" class="binding-help">
      <p v-if="!choices.length" role="status">此房间在所选时段暂无可排的{{roleName}}。请核对直播间角色及任职有效期。<template v-if="!canBind">请联系项目负责人关联人员。</template></p>
      <a-button v-if="canBind" type="link" size="small" :disabled="disabled || binding" @click="openBinding">{{choices.length?'关联其他':'立即关联'}}{{roleName}}</a-button>
    </div>
    <a-modal v-model:open="dialog" :title="'关联直播间'+roleName" :closable="!binding" :keyboard="!binding" :mask-closable="false"
      ok-text="关联并选用" cancel-text="取消" :confirm-loading="binding" :cancel-button-props="{disabled:binding}"
      :ok-button-props="{disabled:!employeeId || pending}" @ok="bind">
      <p class="binding-target">{{location || '直播间关联 #'+roomId}}</p>
      <p>从 {{businessDate}} 起，{{bindUntil ? '至 '+bindUntil+'（不含当日）' : '长期有效'}}。此次关联单独保存，取消排班也会保留。</p>
      <a-alert v-if="bindingError" type="error" role="alert" show-icon :message="bindingError" />
      <a-alert v-else-if="!pending && !employees.length" type="info" message="没有可补充的员工，请核对花名册、入职日期和部门权限。" />
      <a-form layout="vertical">
        <LedgerField v-model="employeeId" field="employee_id" :input-id="'bind-'+field" :label="'选择'+roleName"
          :choices="employees" :disabled="pending || binding" required />
      </a-form>
    </a-modal>
  </div>
</template>
<style scoped>
.shift-host-field{min-inline-size:0}
p{margin:0 0 12px;color:var(--muted);font-size:13px}
.binding-help{margin:-10px 0 12px}
.binding-help p{margin:0 0 4px}
.binding-help button{padding-inline:0}
.binding-target{color:inherit;font-size:14px;font-weight:500;overflow-wrap:anywhere}
</style>
