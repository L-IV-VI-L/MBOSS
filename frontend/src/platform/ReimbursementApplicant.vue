<script setup lang="ts">
/** 报销日期或部门变化时清除旧人选，只采用最近一次查询。 */
import { onBeforeUnmount, ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, request } from './api'
import LedgerField from './LedgerField.vue'

const props = defineProps<{ department?: number; date?: string; disabled?: boolean }>()
const selected = defineModel<number>()
type Person = { employee_id: number; full_name?: string; employee_no?: string }
type Choice = { value: number; label: string }
const choices = ref<Choice[]>([])
const loading = ref(false)
const byNumber = ref(false)
const error = ref('')
let generation = 0

async function load() {
  const token = ++generation
  selected.value = undefined
  choices.value = []
  byNumber.value = false
  error.value = ''
  loading.value = false
  if (!props.department || !props.date) return
  const path = '/api/finance/reimbursements/applicants/'
  const query = new URLSearchParams({
    department_id: String(props.department), reimbursement_date: props.date, page_size: '100',
  })
  loading.value = true
  try {
    const first = await request<Page<Person>>(path + '?' + query)
    const people = await allPages(path, first)
    if (generation === token) {
      choices.value = people.map(person => ({
        value: person.employee_id,
        label: [person.full_name, person.employee_no, '#' + person.employee_id].filter(Boolean).join(' · '),
      }))
    }
  } catch (cause) {
    if (generation !== token) return
    if (cause instanceof ApiError && cause.status === 403) byNumber.value = true
    else error.value = errorMessage(cause)
  } finally {
    if (generation === token) loading.value = false
  }
}
watch([() => props.department, () => props.date], load, { immediate: true })
onBeforeUnmount(() => { ++generation })
</script>

<template>
  <div>
    <LedgerField v-model="selected" field="applicant_id" input-id="business-applicant_id" required
      :choices="byNumber ? undefined : choices" :disabled="disabled || !department || !date || loading || !!error" />
    <p v-if="!department || !date">先选择报销日期和部门。</p>
    <p v-else-if="loading" role="status">正在读取当天任职人员…</p>
    <p v-else-if="error" role="alert">{{ error }} <a-button @click="load">重试</a-button></p>
    <p v-else-if="byNumber">当前账号无法查询该部门当天的人员名单，可填写已知的员工编号。</p>
    <p v-else-if="!choices.length" role="status">该部门在报销当天没有可选人员。</p>
  </div>
</template>
