<script setup lang="ts">
/** 出勤、工资奖扣和工资试算各自按办理权限和所属月读取任职。 */
import { ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, request } from './api'
import LedgerField from './LedgerField.vue'

const props = defineProps<{ month?:string; department?:string; disabled?:boolean; kind:'attendance'|'wage'|'payroll' }>()
const sources = {
  attendance: {path:'attendance-months', empty:'该月没有可登记出勤的任职。'},
  wage: {path:'wage-entries', empty:'该月没有可登记工资奖扣的任职。'},
  payroll: {path:'payroll-runs', empty:'该月没有可试算工资的任职。'},
} as const
const assignment = defineModel<number>()
type Choice = {id:number; full_name?:string; employee_no?:string; effective_on?:string; position_name?:string}
const choices = ref<{value:number;label:string}[]>([])
const loading = ref(false), failure = ref(''), knownNumber = ref(false)
let generation = 0
async function load() {
  const token = ++generation
  assignment.value = undefined; choices.value = []; failure.value = ''; loading.value = false; knownNumber.value = false
  if (!props.month) return
  loading.value = true
  try {
    const path = '/api/hr/'+sources[props.kind].path+'/assignments/'
    const query=new URLSearchParams({period_month:props.month,page_size:'100'})
    if(props.department)query.set('workspace_department',props.department)
    const first = await request<Page<Choice>>(path+'?'+query)
    const rows = await allPages(path, first)
    if (token !== generation) return
    choices.value = rows.map(row => ({value:row.id, label:[
      row.full_name, row.employee_no, row.position_name,
      row.effective_on && row.effective_on !== '***' ? row.effective_on+' 起任' : undefined, '任职 #'+row.id,
    ].filter(text=>text && text !== '***').join(' · ')}))
  } catch (error) {
    if (token === generation) {
      if (!props.department && error instanceof ApiError && error.status === 403) knownNumber.value = true
      else failure.value = errorMessage(error)
    }
  }
  finally { if (token === generation) loading.value = false }
}
watch([() => props.month, () => props.kind, () => props.department],load,{immediate:true})
</script>
<template>
  <div>
    <LedgerField v-model="assignment" field="assignment_id" input-id="business-assignment_id" :label="kind==='payroll' ? '计薪任职' : '当月任职'"
      :choices="knownNumber ? undefined : choices" :disabled="disabled || !month || loading || !!failure" required />
    <span v-if="!month">先填写所属月份。</span>
    <span v-else-if="loading" role="status">正在读取当月任职…</span>
    <span v-else-if="failure" role="alert">{{ failure }} <a-button @click="load">重试</a-button></span>
    <span v-else-if="knownNumber">当前账号没有当月任职候选查询权限。可填写已知的任职编号，提交时核对办理权限。</span>
    <span v-else-if="!choices.length">{{ sources[kind].empty }}</span>
  </div>
</template>
