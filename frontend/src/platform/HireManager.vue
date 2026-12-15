<script setup lang="ts">
/** 直属上级选填。按需检索当前账号可见的在职员工，名单慢或不可用时仍可登记入职。 */
import { onBeforeUnmount, ref } from 'vue'
import type { Page } from '../shared/types'
import { readQuery, errorMessage } from './api'
import { useLatestQuery } from './search'

defineProps<{disabled:boolean}>()
const selected = defineModel<number>()
type Employee = { employee_id:number; full_name?:string; employee_no?:string }
const items = ref<{value:number;label:string}[]>([])
const query = useLatestQuery()
const loading = ref(false), open = ref(false), error = ref('')
let timer:number|undefined
let next:string|null = null

async function load(url:string) {
  const signal = query.begin()
  loading.value = true
  try {
    const page = await readQuery<Page<Employee>>(url,signal)
    if (signal.aborted) return
    const seen = new Set(items.value.map(item=>item.value))
    for (const row of page.results) {
      if (!Number.isSafeInteger(row.employee_id) || seen.has(row.employee_id)) continue
      seen.add(row.employee_id)
      items.value.push({value:row.employee_id, label:[row.full_name,row.employee_no ?? '#'+row.employee_id].filter(Boolean).join(' · ')})
    }
    next = page.next
  } catch (reason) {
    if (!signal.aborted) error.value = errorMessage(reason) + ' 可重新搜索，或留空后补。'
  } finally {
    if (!signal.aborted) loading.value = false
  }
}
function cancel() {
  window.clearTimeout(timer)
  query.cancel()
  loading.value = false
}
function search(text:string) {
  cancel()
  items.value = []
  next = null
  error.value = ''
  const params = new URLSearchParams({page_size:'20'})
  if (text.trim()) params.set('search',text.trim())
  loading.value = true
  timer = window.setTimeout(()=>load('/api/hr/employees/?'+params),250)
}
function toggle(visible:boolean) {
  open.value = visible
  if (visible) search('')
  else cancel()
}
function scroll(event:UIEvent) {
  const list = event.target as HTMLElement
  if (next && !loading.value && !error.value && list.scrollHeight-list.scrollTop-list.clientHeight<40) void load(next)
}
function keydown(event:KeyboardEvent) {
  if (open.value && event.key==='Escape') {
    event.stopPropagation()
    toggle(false)
  }
}
function popupRoot(node:HTMLElement) { return node.closest<HTMLElement>('.ant-modal-content') ?? document.body }
onBeforeUnmount(cancel)
</script>

<template>
  <a-form-item label="直属上级" html-for="business-manager_employee_id">
    <a-select id="business-manager_employee_id" v-model:value="selected" show-search allow-clear :filter-option="false"
      :options="items" :open="open" :loading="loading" :disabled="disabled" placeholder="输入姓名或工号搜索"
      :not-found-content="loading ? '正在查询…' : error || '没有匹配的在职员工'"
      :get-popup-container="popupRoot" @dropdown-visible-change="toggle" @input-key-down="keydown"
      @search="search" @popup-scroll="scroll" />
    <span v-if="error && (!open || items.length)" role="status">{{ error }}</span>
  </a-form-item>
</template>
