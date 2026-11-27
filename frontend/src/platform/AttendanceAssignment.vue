<script setup lang="ts">
/** 按出勤所属月读取任职，包括该月曾调岗或离职的员工。 */
import { ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, request } from './api'
import LedgerField from './LedgerField.vue'

const props = defineProps<{ month?:string; disabled?:boolean; wageEntry?:boolean }>()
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
    const path = props.wageEntry ? '/api/hr/wage-entries/assignments/' : '/api/hr/attendance-months/assignments/'
    const first = await request<Page<Choice>>(path+'?'+new URLSearchParams({period_month:props.month,page_size:'100'}))
    const rows = await allPages(path, first)
    if (token !== generation) return
    choices.value = rows.map(row => ({value:row.id, label:[
      row.full_name, row.employee_no, row.position_name,
      row.effective_on && row.effective_on !== '***' ? row.effective_on+' 起任' : undefined, '任职 #'+row.id,
    ].filter(text=>text && text !== '***').join(' · ')}))
  } catch (error) {
    if (token === generation) {
      if (error instanceof ApiError && error.status === 403) knownNumber.value = true
      else failure.value = errorMessage(error)
    }
  }
  finally { if (token === generation) loading.value = false }
}
watch(() => props.month,load,{immediate:true})
</script>
<template>
  <div>
    <LedgerField v-model="assignment" field="assignment_id" input-id="business-assignment_id" label="当月任职"
      :choices="knownNumber ? undefined : choices" :disabled="disabled || !month || loading || !!failure" required />
    <span v-if="!month">先填写所属月份。</span>
    <span v-else-if="loading" role="status">正在读取当月任职…</span>
    <span v-else-if="failure" role="alert">{{ failure }} <a-button @click="load">重试</a-button></span>
    <span v-else-if="knownNumber">当前账号没有当月任职候选查询权限。可填写已知的任职编号，提交时核对办理权限。</span>
    <span v-else-if="!choices.length">{{ wageEntry ? '该月没有可登记工资奖扣的任职。' : '该月没有可登记出勤的任职。' }}</span>
  </div>
</template>
