<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { allPages, errorMessage, request } from './api'
import type { Page } from '../shared/types'

const props = defineProps<{disabled?:boolean; initialMonth?:string}>()
const selected = defineModel<number>()
// 从已查询的绩效归属月开始登记；草稿发放月由复核时的工资状态决定。
const month = ref(props.initialMonth || new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date()))
type Result = {result_id:number;employee_name:string;result_kind?:string;result_version?:number;original_amount:string}
const options = ref<{value:number;label:string}[]>([])
const loading = ref(false), error = ref('')
let version = 0
const dropdownOpen = ref(false)
function popupRoot(node:HTMLElement) { return node.closest<HTMLElement>('.ant-modal-content') ?? document.body }
function handleKey(event:KeyboardEvent) {
  if(event.key==='Escape' && dropdownOpen.value) {
    event.stopPropagation()
    dropdownOpen.value=false
  }
}
async function load() {
  const token=++version
  selected.value=undefined
  options.value=[];error.value='';loading.value=false
  if(!month.value)return
  loading.value=true
  const url='/api/hr/performance-adjustments/results/'
  try {
    const page=await request<Page<Result>>(url+'?'+new URLSearchParams({business_month:month.value,page_size:'100'}))
    const rows=await allPages(url,page)
    if(token===version) options.value=rows.map(row=>({value:row.result_id,label:[
      row.employee_name,row.result_kind,'#'+row.result_id,row.result_version && 'V'+row.result_version,
      row.original_amount+' 元',
    ].filter(Boolean).join(' · ')}))
  } catch(reason) {if(token===version) error.value=errorMessage(reason)}
  finally {if(token===version) loading.value=false}
}
watch(month,load,{immediate:true})
onUnmounted(()=>{++version})
</script>
<template>
  <div>
    <a-form-item label="绩效归属月" html-for="manual-result-month" required>
      <a-input id="manual-result-month" v-model:value="month" type="month" :disabled="props.disabled"/>
    </a-form-item>
    <a-form-item label="原绩效" html-for="business-result_id" required>
      <a-select id="business-result_id" v-model:value="selected" show-search option-filter-prop="label"
        placeholder="按姓名、绩效类别或编号搜索" :disabled="props.disabled || loading || !options.length" :options="options"
        :open="dropdownOpen" @dropdown-visible-change="dropdownOpen=$event" @input-key-down="handleKey" :get-popup-container="popupRoot"/>
    </a-form-item>
    <p v-if="error" role="alert">{{error}} <a-button @click="load">重试</a-button></p>
    <p v-else-if="loading" role="status">正在读取已确认绩效…</p>
    <p v-else-if="month && !options.length" role="status">该月暂无可调整的已确认绩效。</p>
  </div>
</template>
