<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 两种五层定义分别比较来源。跨场逐层累计，转化按同组分母重算。 */
import { ref, watch } from 'vue'
import { errorMessage, request } from './api'
export type FunnelTemplate={key:string;name:string;stages:{code:string;label:string;aliases:string[]}[]}
type Row={session_id:number;day:string;state:string;sources:number[];counts:(number|null)[];rates:(string|null)[]}
type Report={stages:string[];results:Row[];counts:(number|null)[];rates:(string|null)[]}
const props=defineProps<{session:number;month:string;templates:FunnelTemplate[];revision:number}>()
const emit=defineEmits<{source:[session:number,id:number]}>()
const opened=ref(false),month=ref(props.month),template=ref(''),report=ref<Report>(),error=ref(''),busy=ref(false)
let generation=0
const states:Record<string,string>={MISSING:'缺已确认来源',CONFLICT:'同场多份来源待核',INCOMPLETE:'部分层级待补',READY:'已确认'}
async function load(){
  const token=++generation;report.value=undefined;error.value='';busy.value=false
  if(!opened.value || !template.value || !/^\d{4}-(0[1-9]|1[0-2])$/.test(month.value))return
  busy.value=true
  try{
    const data=await request<Report>('/api/pm/live-sessions/'+props.session+'/funnel-report/?'+new URLSearchParams({month:month.value,template:template.value}))
    if(token===generation)report.value=data
  }catch(e){if(token===generation)error.value=errorMessage(e)}
  finally{if(token===generation)busy.value=false}
}
watch(()=>[props.session,month.value,template.value,opened.value,props.revision],load)
function toggle(){if(!template.value)template.value=props.templates[0]?.key??'';opened.value=!opened.value}
</script>
<template>
  <section class="month-report" aria-label="项目月度转化漏斗">
    <a-button @click="toggle">{{opened?'收起跨场漏斗':'核对跨场漏斗'}}</a-button>
    <template v-if="opened">
      <div class="filters"><label>来源月份 <input type="month" v-model="month"></label>
        <label>统计模板 <select v-model="template" aria-label="统计模板"><option v-for="t in templates" :key="t.key" :value="t.key">{{t.name}}</option></select></label></div>
      <p>按本项目可查看的已确认场次汇总。跨场人数逐场累计，同一人在不同场次可重复计入。</p>
      <p v-if="busy" role="status">读取中…</p><p v-else-if="error" role="alert">{{error}} <a-button @click="load">重试</a-button></p>
      <template v-else-if="report">
        <p v-if="!report.results.length">本月没有可查看的已确认场次。</p>
        <div v-else class="scroll"><table><thead><tr><th>场次 / 原单</th><th v-for="label in report.stages" :key="label">{{label}}</th></tr></thead>
          <tbody><tr><th>合计</th><td v-for="(n,i) in report.counts" :key="i">{{n??'待核'}}</td></tr>
            <tr><th>上一层→本层</th><td>—</td><td v-for="(rate,i) in report.rates" :key="i">{{rate===null?'不可计算':formatDecimal(rate)+'%'}}</td></tr>
            <tr v-for="row in report.results" :key="row.session_id"><th>{{row.day}} · #{{row.session_id}}<small>{{states[row.state]}}</small>
              <button v-for="id in row.sources" :key="id" type="button" @click="emit('source',row.session_id,id)">原单 #{{id}}</button></th>
              <td v-for="(n,i) in row.counts" :key="i">{{n??'待核'}}<small v-if="i">{{row.rates[i-1]===null?'不可计算':formatDecimal(row.rates[i-1])+'%'}}</small></td></tr>
          </tbody></table></div>
      </template>
    </template>
  </section>
</template>
<style scoped>
.month-report{margin:var(--space-3) 0}.filters{display:flex;gap:var(--space-3);flex-wrap:wrap;margin:var(--space-3) 0}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse}th,td{border-bottom:1px solid var(--line);padding:var(--space-2);white-space:nowrap}
th{text-align:left}td{text-align:right;font-variant-numeric:tabular-nums}small{display:block;color:var(--muted);font-weight:normal}p{color:var(--muted)}
th button{color:var(--primary);border:0;background:transparent;cursor:pointer}
</style>
