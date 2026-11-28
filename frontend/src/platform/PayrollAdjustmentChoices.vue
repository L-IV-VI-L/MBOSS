<script setup lang="ts">
/** 按计薪任职及月份列出可见原单，保留既有其他类别按编号录入的方式。 */
import { computed, ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { display } from './businessResources'
import { allPages, ApiError, errorMessage, request } from './api'
const props=defineProps<{assignment?:number;month?:string;canQuery:boolean;disabled?:boolean;initial?:string}>()
const model=defineModel<(number|string)[]>()
type Entry={id:number;entry_kind:string;entry_amount:string;source_record_key:string;reason:string}
const rows=ref<Entry[]>([]), loading=ref(false), error=ref(''), restricted=ref(false)
const options=computed(()=>rows.value.map(row=>({value:String(row.id),label:
  [row.source_record_key,display('entry_kind',row.entry_kind),row.entry_amount+' 元',row.reason].join(' · ')})))
const selected=computed(()=>model.value?.map(String) ?? (props.initial?.match(/\d+/g) ?? []))
let generation=0
async function load(){
  const token=++generation
  rows.value=[];loading.value=false;error.value='';restricted.value=false
  if(!props.canQuery || !props.assignment || !props.month)return
  loading.value=true
  try {
    const path='/api/hr/wage-entries/choices/'
    const query=new URLSearchParams({assignment_id:String(props.assignment),period_month:props.month.slice(0,7),page_size:'100'})
    const first=await request<Page<Entry>>(path+'?'+query)
    const items=await allPages(path,first)
    if(token===generation)rows.value=items
  }catch(cause){
    if(token===generation){
      if(cause instanceof ApiError && cause.status===403)restricted.value=true
      else error.value=errorMessage(cause)
    }
  }finally{if(token===generation)loading.value=false}
}
const inputError=ref(''), dropdownOpen=ref(false)
watch(()=>[props.assignment,props.month,props.canQuery],(_,prior)=>{
  if(prior && prior.length){
    model.value=undefined
    inputError.value=''
    dropdownOpen.value=false
  }
  void load()
},{immediate:true})
function closeOptions(event:KeyboardEvent){
  // 第一次 Esc 收起选项，保留正在编辑的试算单；选项已收起时交回外层对话框。
  if(dropdownOpen.value){event.stopPropagation();dropdownOpen.value=false}
}
function change(values:string[]){
  if(values.some(v=>!/^\d+$/.test(v) || !Number.isSafeInteger(Number(v)) || Number(v)<1)){
    // 保留错填的标签，提交校验会拦下整张试算；删去后才能继续。
    model.value=values
    inputError.value='请选用已确认的奖扣，或输入有效的原单编号。';return
  }
  inputError.value=''
  model.value=[...new Set(values.map(Number))]
}
function popup(node:HTMLElement){return node.closest<HTMLElement>('.ant-modal-content') ?? document.body}
</script>
<template>
  <a-form-item label="采用奖扣" html-for="business-adjustment_ids" @keydown.esc.capture="closeOptions">
    <a-select id="business-adjustment_ids" :value="selected" :options="options" :disabled="disabled" :loading="loading"
      mode="tags" :open="dropdownOpen" @dropdown-visible-change="dropdownOpen=$event" option-filter-prop="label" :token-separators="[',','，']" :get-popup-container="popup" allow-clear
      placeholder="选择原单或输入其他奖扣编号" @update:value="change" />
    <p v-if="inputError" role="alert">{{inputError}}</p>
    <p v-if="error" role="alert">{{error}} <a-button size="small" @click="load">重试</a-button></p>
    <small v-else-if="restricted">当前权限仅支持填写已知来源编号。</small>
  </a-form-item>
</template>
