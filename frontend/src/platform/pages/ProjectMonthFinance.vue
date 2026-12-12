<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 同一项目同一自然月直接读取两套已有报表；应收按月末截至日，原单分页不改变汇总。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../api'
import { financeOriginal, metricLabels, money, type Amounts, type Originals, type Source } from '../financeAnalysis'
import { session } from '../session'
import { narrowed, temporaryFailure } from '../refresh'
const props=defineProps<{project:number;month:string;refreshCount:number}>()
type Kind='overview'|'collections'
const metrics=['income','invoiced','cash','balance'] as const
type Metric=typeof metrics[number]
type Lines=Originals & {totals:Amounts}
const totals=ref<Partial<Record<Kind,Amounts>>>({}),requestError=ref(''),original=ref<Metric>()
const lines=ref<Lines>(),updatedLines=ref<Lines>(),lineError=ref(''),loadingLines=ref(false),page=ref(1),size=10
let current=0,detail=0
const kindFor=(key:Metric):Kind=>key==='balance'?'collections':'overview'
const cards=computed(()=>metrics.flatMap(key=>{
  const amounts=totals.value[kindFor(key)]
  return amounts && Object.hasOwn(amounts,key)?[{key,label:metricLabels[key],value:money(amounts[key])}]:[]
}))
function fetchLines(kind:Kind,number:number,metric?:Metric){
  const params=new URLSearchParams({start_month:props.month,end_month:props.month,page:String(number),page_size:metric?String(size):'1'})
  if(metric)params.set('source_metric',metric)
  return request<Lines>('/api/finance/analytics/'+kind+'/'+props.project+'/?'+params)
}
function close(){++detail;original.value=undefined;lines.value=undefined;updatedLines.value=undefined}
async function load(quiet=false){
  const seq=++current
  if(!quiet){close();totals.value={}}
  requestError.value=''
  await Promise.all((['overview','collections'] as const).map(async kind=>{
    try{const data=await fetchLines(kind,1);if(seq===current)totals.value[kind]=data.totals}
    catch(e){if(seq===current){
      if(!temporaryFailure(e)){delete totals.value[kind];if(original.value && kindFor(original.value)===kind)close()}
      if(!(e instanceof ApiError && e.status===403))requestError.value=errorMessage(e)
    }}
  }))
  if(quiet && seq===current && original.value)await open(original.value,page.value,true)
}
async function open(metric:Metric,number=1,quiet=false){
  const seq=++detail;original.value=metric;page.value=number;lineError.value=''
  if(!quiet){lines.value=undefined;updatedLines.value=undefined;loadingLines.value=true}
  try{const data=await fetchLines(kindFor(metric),number,metric);if(seq===detail){
    if(quiet && lines.value && !narrowed(lines.value,data) && JSON.stringify(lines.value)!==JSON.stringify(data))updatedLines.value=data
    else{lines.value=data;updatedLines.value=undefined}
  }}
  catch(e){if(seq===detail){lineError.value=errorMessage(e);if(!temporaryFailure(e)){lines.value=undefined;updatedLines.value=undefined}}}
  finally{if(seq===detail)loadingLines.value=false}
}
function location(row:Source){return financeOriginal(row,code=>session.menus.some(m=>m.code===code),lines.value?.as_of)}
watch(()=>[props.project,props.month],()=>load(),{immediate:true})
watch(()=>props.refreshCount,()=>load(true))
onBeforeUnmount(()=>{current++;detail++})
</script>
<template>
  <section v-if="cards.length||requestError" class="money-panel" aria-label="本月财务票款">
    <h3>本月财务票款</h3>
    <div class="money-cards"><button v-for="card in cards" :key="card.key" :data-metric="card.key" :aria-label="card.label+'，核对原单'" @click="open(card.key)">
      <span>{{card.label}}（元）</span><strong>{{card.value}}</strong></button></div>
    <p v-if="requestError" role="status">{{requestError}} <a-button size="small" @click="load(true)">重新读取</a-button></p>
    <a-drawer :open="!!original" :title="original ? metricLabels[original]+' · 原单明细' : ''" :width="'min(540px,100vw)'" @close="close">
      <a-skeleton v-if="loadingLines" :paragraph="{rows:3}"/>
      <a-alert v-if="lineError" type="warning" :message="lineError" show-icon><template #action><a-button v-if="original" @click="open(original,page,true)">重试</a-button></template></a-alert>
      <p v-if="updatedLines" role="status">原单明细有更新 <a-button size="small" @click="lines=updatedLines;updatedLines=undefined">查看新版</a-button></p>
      <template v-if="lines">
        <p>{{lines.project_name}} · {{month}} · 共 {{lines.count}} 条原单记录</p>
        <p v-if="original==='balance'">余额截至 {{lines.as_of}}。同时列出本期核销、冲回作为复核依据。</p>
        <ul><li v-for="(row,i) in lines.results" :key="[row.kind,row.source_resource,row.source_id,i].join('-')">
          <div><strong>{{row.kind}}</strong><router-link v-if="location(row)" :to="location(row)!">{{row.label}}</router-link><span v-else>{{row.label}}</span></div>
          <div class="values"><span>{{row.on}}</span><strong>{{money(row.amount)}} 元</strong></div></li></ul>
        <a-pagination v-if="lines.count>size && original" :current="page" :page-size="size" :total="lines.count" :show-size-changer="false" @change="open(original!,$event)"/>
        <a-empty v-if="!lines.count" description="该项目本月没有此类财务原单"/>
      </template>
    </a-drawer>
  </section>
</template>
<style scoped>
.money-panel{padding:var(--space-5);background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-card);min-width:0}
h3{font-size:var(--el-font-size-medium);margin:0}.money-cards{display:grid;gap:var(--space-3);grid-template-columns:repeat(auto-fit,minmax(min(100%,9rem),1fr));margin-top:var(--space-3)}
.money-cards button{display:grid;gap:var(--space-2);padding:var(--space-3);border:1px solid var(--line);border-radius:var(--radius-md);background:var(--surface);color:var(--ink);text-align:left;cursor:pointer}
.money-cards button:hover,.money-cards button:focus-visible{border-color:var(--primary);background:var(--primary-soft)}.money-cards button span,.values span{color:var(--muted)}
.money-cards button strong{font-size:var(--el-font-size-extra-large);font-variant-numeric:tabular-nums}
ul{padding:0;list-style:none}li{display:flex;justify-content:space-between;gap:var(--space-2);padding:var(--space-3) 0;border-bottom:1px solid var(--line)}
li div{display:grid;gap:var(--space-1);min-width:0;overflow-wrap:anywhere}li .values{text-align:right;flex-shrink:0;font-variant-numeric:tabular-nums}
@media(max-width:700px){.money-panel{padding:var(--space-3)}}
</style>
