<script setup lang="ts">
/** 按房间和完整计划时段读取可选主播，条件变化时清除过期选择。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { allPages, errorMessage, request } from './api'
import type { Page } from '../shared/types'
import LedgerField from './LedgerField.vue'

const props=defineProps<{field:'host_id'|'second_host_id'|'control_id';roomId?:number;businessDate?:string;
  start?:string;end?:string;modelValue?:number;disabled?:boolean;excludeId?:number}>()
const roleName=computed(()=>props.field==='control_id' ? '场控' : '主播')
const emit=defineEmits<{'update:modelValue':[id:number|undefined]}>()
type Person = {employee_id:number;full_name?:string;employee_no?:string}
const choices=ref<{value:number;label:string}[]>([]), loading=ref(false), error=ref('')
const valid = computed(()=>!!props.roomId && !!props.businessDate && !!props.start && !!props.end &&
  props.start.slice(0,10)===props.businessDate && props.end>props.start)
let revision=0
async function load() {
  const ticket=++revision
  choices.value=[];error.value='';loading.value=false
  if(props.modelValue!==undefined) emit('update:modelValue',undefined)
  if(!valid.value) return
  loading.value=true
  try {
    const path='/api/pm/shifts/host-options/'
    const query=new URLSearchParams({field:props.field,project_room_id:String(props.roomId),business_date:props.businessDate!,
      planned_start_at:props.start!+'+08:00',planned_end_at:props.end!+'+08:00',page_size:'100'})
    const first=await request<Page<Person>>(path+'?'+query)
    const people=await allPages<Person>(path,first)
    if(ticket===revision) choices.value=people.map(row=>({value:row.employee_id,
      label:[row.full_name,row.employee_no].filter(Boolean).join(' · ') || '员工 #'+row.employee_id}))
  } catch(reason) {if(ticket===revision) error.value=errorMessage(reason)}
  finally {if(ticket===revision) loading.value=false}
}
watch(()=>[props.roomId,props.businessDate,props.start,props.end],load,{immediate:true})
watch(()=>props.excludeId,id=>{if(id!==undefined && id===props.modelValue) emit('update:modelValue',undefined)})
onBeforeUnmount(()=>{++revision})
</script>
<template>
  <div class="shift-host-field">
    <LedgerField :field="field" :input-id="'business-'+field" :model-value="modelValue" :choices="choices.filter(p=>p.value!==excludeId)"
      :disabled="disabled || !valid || loading || !choices.length" :required="field==='host_id'" @update:model-value="emit('update:modelValue',$event)" />
    <p v-if="error" role="alert">{{error}} <a-button type="link" @click="load">重试</a-button></p>
    <p v-else-if="!valid && field==='host_id'">先选择直播间、业务日及计划起止时间。</p>
    <p v-else-if="valid && loading" role="status">正在查询可选{{roleName}}…</p>
    <p v-else-if="valid && !choices.length" role="status">此房间在所选时段暂无可排的{{roleName}}。</p>
  </div>
</template>
<style scoped>
.shift-host-field{min-inline-size:0}
p{margin:0 0 12px;color:var(--muted);font-size:13px}
</style>
