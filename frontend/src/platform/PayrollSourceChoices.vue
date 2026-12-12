<script setup lang="ts">
/** 工资试算按月份和任用列候选，多笔来源仍按原编号提交。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { formatDecimal } from '../shared/decimal'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, readQuery } from './api'
import { useLatestQuery, useTextFilter } from './search'
import { display } from './businessResources'

const props=defineProps<{kind:'performance'|'adjustment';assignment?:number;month?:string;recordId?:number;disabled?:boolean;initial?:string}>()
const model=defineModel<number[]>()
type Entry={
  id?:number; result_id?:number; result_kind?:string; result_version?:number|string; original_amount?:string; project_name?:string
  entry_kind?:string; entry_amount?:string; source_record_key?:string; reason?:string
}
const rows=ref<Entry[]>([]), loading=ref(false), failure=ref(''), restricted=ref(false)
const query=ref(''), input=ref(''), inputError=ref('')
const performance=computed(()=>props.kind==='performance')
const label=computed(()=>performance.value?'采用绩效':'采用奖扣')
const fieldId=computed(()=>performance.value?'business-performance_ids':'business-adjustment_ids')
const ready=computed(()=>Boolean(props.month && (props.assignment || props.recordId)))
const selected=computed(()=>model.value ?? (props.initial?.match(/\d+/g) ?? []).map(Number))
const choices=computed(()=>rows.value.flatMap(row=>{
  const id=row.result_id ?? row.id
  if(!id)return []
  const amount=performance.value ? row.original_amount : row.entry_amount
  const title=performance.value
    ? [row.project_name, row.result_kind && row.result_kind!=='***'?row.result_kind:'绩效结果'].filter(Boolean).join(' · ')
    : [display('entry_kind',row.entry_kind), row.reason].filter(Boolean).join(' · ')
  const info=performance.value
    ? [props.month?.slice(0,7), typeof row.result_version==='number'?'第 '+row.result_version+' 版':undefined,'绩效 '+id].filter(Boolean).join(' · ')
    : row.source_record_key
  return [{id,title,info,amount:amount==='***'?'金额已脱敏':amount==null?'':formatDecimal(amount,{grouping:true})+' 元'}]
}))
const visible = useTextFilter(choices, query, row => [row.title, row.info, row.amount, String(row.id)])
// 全选与逐行勾选共享编号集合，避免每行遍历全部已选项。
const selectedIds = computed(() => new Set(selected.value))
const choiceIds = computed(() => new Set(choices.value.map(row => row.id)))
const known = computed(() => selected.value.filter(id => !choiceIds.value.has(id)))
const allSelected = computed(() => choices.value.every(row => selectedIds.value.has(row.id)))
const lookup = useLatestQuery()
let generation=0
async function load() {
  const ticket=++generation
  const signal = lookup.begin()
  rows.value=[];failure.value='';restricted.value=false;loading.value=false
  if(!ready.value)return
  const path=performance.value
    ? '/api/hr/payroll-runs/'+(props.recordId?props.recordId+'/':'')+'performance-choices/'
    : '/api/hr/wage-entries/choices/'
  const params=new URLSearchParams({page_size:'100'})
  if(!performance.value || !props.recordId){
    if(!props.assignment)return
    params.set('assignment_id',String(props.assignment))
    params.set('period_month',props.month!.slice(0,7))
  }
  loading.value=true
  try{
    const page=await readQuery<Page<Entry>>(path+'?'+params,signal)
    const data=await allPages(path,page,signal)
    if(ticket===generation)rows.value=data
  }catch(error){
    if(ticket===generation){
      restricted.value=error instanceof ApiError && error.status===403
      if(!restricted.value)failure.value=errorMessage(error)
    }
  }finally{if(ticket===generation)loading.value=false}
}
watch(()=>[props.assignment,props.month,props.recordId],()=>{
  query.value='';input.value='';inputError.value=''
  void load()
},{immediate:true})
onUnmounted(()=>{++generation})
function toggle(id:number,on:boolean){
  model.value=on?[...new Set([...selected.value,id])]:selected.value.filter(value=>value!==id)
}
function selectAll(){
  model.value=[...new Set([...selected.value,...choices.value.map(v=>v.id)])]
}
function addKnown(){
  const parts=input.value.trim().split(/[,，、\s]+/).filter(Boolean)
  if(!parts.length || parts.some(p=>!/^\d+$/.test(p) || !Number.isSafeInteger(Number(p)) || Number(p)<1)){
    inputError.value='请填写有效编号，多个编号用逗号分隔。'
    return
  }
  model.value=[...new Set([...selected.value,...parts.map(Number)])]
  input.value='';inputError.value=''
}
</script>

<template>
  <section class="payroll-choices" :aria-label="label" :aria-busy="loading">
    <header class="choice-head"><h3>{{label}}</h3><span aria-live="polite">已选 {{selected.length}} 笔</span></header>
    <p v-if="!ready" class="choice-note">先选工资所属月和计薪任职。</p>
    <p v-else-if="loading" role="status" class="choice-note">正在读取当月明细…</p>
    <p v-else-if="failure" role="alert" class="choice-note">{{failure}} <a-button size="small" @click="load">重试</a-button></p>
    <p v-else-if="restricted" class="choice-note">当前账号无候选明细查看权限。</p>
    <p v-else-if="!choices.length" class="choice-note">这个员工当月暂无可选的已确认{{performance?'绩效':'奖扣'}}。</p>
    <template v-else>
      <label v-if="choices.length>5" class="choice-search">搜索{{performance?'绩效':'奖扣'}}<a-input v-model:value="query" allow-clear :disabled="disabled" /></label>
      <ul class="choice-list">
        <li v-for="item in visible" :key="item.id">
          <label>
            <input type="checkbox" :checked="selectedIds.has(item.id)" :disabled="disabled" @change="toggle(item.id,($event.target as HTMLInputElement).checked)" />
            <span class="choice-text"><strong>{{item.title}}</strong><small v-if="item.info">{{item.info}}</small></span>
            <span v-if="item.amount" class="choice-amount">{{item.amount}}</span>
          </label>
        </li>
      </ul>
      <p v-if="!visible.length" role="status" class="choice-note">没有符合条件的明细。</p>
    </template>
    <ul v-if="known.length && !loading" class="known-choices" aria-label="已选来源编号">
      <li v-for="id in known" :key="id"><span>编号 {{id}}</span><a-button type="link" size="small" :disabled="disabled" :aria-label="'移除编号 '+id" @click="toggle(id,false)">移除</a-button></li>
    </ul>
    <div v-if="ready && (selected.length || !performance && choices.length)" class="choice-actions">
      <a-button v-if="!performance && choices.length" size="small" :disabled="disabled || allSelected" @click="selectAll">全选本月奖扣</a-button>
      <a-button v-if="selected.length" type="link" size="small" :disabled="disabled" @click="model=[]">清空{{performance?'绩效':'奖扣'}}</a-button>
    </div>
    <details v-if="ready" class="known-entry">
      <summary>按已知编号添加</summary>
      <div class="known-input">
        <a-input :id="fieldId" v-model:value="input" :aria-label="label+'编号'" placeholder="可输入多个编号，逗号分隔" :disabled="disabled" @update:value="inputError=''" @keydown.enter.prevent.stop="addKnown"/>
        <a-button :disabled="disabled || !input.trim()" @click="addKnown">添加</a-button>
      </div>
      <p v-if="inputError" role="alert" class="choice-note">{{inputError}}</p>
    </details>
  </section>
</template>

<style scoped>
.payroll-choices{grid-column:1/-1;min-width:0;padding:var(--space-3);border:1px solid var(--line);border-radius:var(--radius-md);margin-bottom:var(--space-3)}
.choice-head,.choice-actions,.known-input,.known-choices li{display:flex;align-items:center;gap:var(--space-2)}
.choice-head{justify-content:space-between}.choice-head h3{font-size:var(--el-font-size-medium);font-weight:500;margin:0}
.choice-head span,.choice-note,.choice-text small{color:var(--muted);font-size:var(--el-font-size-small)}
.choice-note{margin:var(--space-2) 0}.choice-search{display:grid;gap:var(--space-1);margin-top:var(--space-2)}
.choice-list,.known-choices{list-style:none;margin:var(--space-2) 0;padding:0}
.choice-list{max-height:12rem;overflow:auto}
.choice-list li{border-bottom:1px solid var(--line)}.choice-list li:last-child{border:0}
.choice-list label{display:flex;align-items:center;gap:var(--space-2);padding:var(--space-2) 0;cursor:pointer}
.choice-list label:hover{background:var(--el-fill-color-light)}
.choice-text{display:grid;flex:1;min-width:0;overflow-wrap:anywhere}.choice-text strong{font-weight:500}
.choice-amount{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.known-entry summary{cursor:pointer;color:var(--primary);font-size:var(--el-font-size-small)}
.known-entry,.known-input{margin-top:var(--space-2)}.known-input .ant-input{min-width:0}
</style>
