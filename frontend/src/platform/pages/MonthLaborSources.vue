<script setup lang="ts">
import { Skeleton as ASkeleton } from 'ant-design-vue'
/** 已确认月结使用冻结的分摊行，待核月份使用当期可采用分摊行。两条路径均由后端裁剪字段。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { errorMessage, request } from '../api'
import { money } from '../financeAnalysis'
import { narrowed, temporaryFailure } from '../refresh'
export type LaborOriginal={source_version?:number|string;open_source?:number;used_amount?:string|null;id?:number;allocation_batch_id?:number;allocated_amount?:string|null}
const props=defineProps<{month:string;resultId?:number;reviewId?:number;rows?:LaborOriginal[];basis?:string;refreshCount:number}>()
const selected=ref(''),detail=ref<Record<string,unknown>>(),pending=ref<Record<string,unknown>>(),error=ref(''),busy=ref(false)
const previousVersion=ref(false)
const labels:Record<string,string>={period_month:'分摊月份',allocation_batch_id:'批次编号',revision_no:'分摊版本',allocated_amount:'本项目分摊（元）',
  employee_name:'员工',project_name:'品牌项目',numerator:'分摊分子',denominator:'分摊分母',payroll_versions:'工资来源版本',social_versions:'社保来源版本',needs_review:'需复核'}
const lines=computed(()=>(props.rows||[]).map(row=>{
  const id=props.resultId?row.open_source:row.id
  const url=Number.isSafeInteger(id)?(props.resultId?'/api/pm/month-results/'+props.resultId+'/sources/'+id+'/':
    '/api/pm/close-reviews/'+props.reviewId+'/labor/'+id+'/?period_month='+props.month):''
  return {batch:props.resultId?row.source_version:row.allocation_batch_id,amount:props.resultId?row.used_amount:row.allocated_amount,url}
}))
let sequence=0
function close(){sequence++;selected.value='';detail.value=undefined;pending.value=undefined;error.value='';busy.value=false;previousVersion.value=false}
async function open(url:string,quiet=false){
  const seq=++sequence
  if(!quiet){detail.value=undefined;pending.value=undefined;busy.value=true}
  selected.value=url;error.value=''
  try{
    const data=await request<Record<string,unknown>>(url)
    if(seq!==sequence)return
    if(quiet && detail.value && !narrowed(detail.value,data) && JSON.stringify(detail.value)!==JSON.stringify(data))pending.value=data
    else{detail.value=data;pending.value=undefined}
  }catch(e){if(seq===sequence){
    error.value=errorMessage(e)
    if(!temporaryFailure(e)){detail.value=undefined;pending.value=undefined}
  }}finally{if(seq===sequence)busy.value=false}
}
watch(lines,()=>{
  if(!selected.value || lines.value.some(row=>row.url===selected.value))return
  // 月结更正后仍可核对当时打开的历史依据；原单接口重新验证此前的读取权。
  if(props.resultId && selected.value.startsWith('/api/pm/month-results/') && !selected.value.startsWith('/api/pm/month-results/'+props.resultId+'/')){
    previousVersion.value=true;void open(selected.value,true)
  }else close()
})
watch(()=>props.refreshCount,()=>{if(selected.value)void open(selected.value,true)})
onBeforeUnmount(close)
</script>
<template>
  <section v-if="selected || lines.length || (basis!==undefined && basis!=='***')" class="labor-sources" aria-label="项目人工分摊">
    <h4>项目人工分摊</h4>
    <ul v-if="lines.length"><li v-for="(row,index) in lines" :key="row.url||index">
      <span>{{month}} · {{resultId?'月结已采用':'待月结采用'}}<template v-if="row.batch!==undefined && row.batch!=='***'"> · 批次 #{{row.batch}}</template></span>
      <strong v-if="row.amount!==undefined && row.amount!=='***'">{{money(row.amount)}} 元</strong>
      <a-button v-if="row.url" type="link" @click="open(row.url)">打开分摊原单</a-button>
    </li></ul>
    <p v-if="basis && basis!=='***' && (!lines.length || basis.includes('利润提成'))">当期核对依据　{{basis}}</p>
    <p v-else-if="!lines.length && !basis">本月尚无有效人工分摊。</p>
    <a-drawer :open="!!selected" title="项目人工分摊原单" :width="'min(520px,100vw)'" @close="close">
      <a-skeleton v-if="busy" :paragraph="{rows:3}"/>
      <p v-if="previousVersion && detail" role="status">月结已有新版，当前显示此前采用的原单。 <a-button size="small" @click="close">查看新版分摊清单</a-button></p>
      <p v-if="error" role="alert">{{error}} <a-button size="small" @click="open(selected,true)">重试</a-button></p>
      <p v-if="pending" role="status">单据有更新 <a-button size="small" @click="detail=pending;pending=undefined">查看新版</a-button></p>
      <dl v-if="detail"><template v-for="(name,key) in labels" :key="key"><template v-if="detail[key]!==undefined">
        <dt>{{name}}</dt><dd>{{typeof detail[key]==='boolean'?(detail[key]?'是':'否'):detail[key]??'待核'}}</dd>
      </template></template></dl>
    </a-drawer>
  </section>
</template>
<style scoped>
.labor-sources{border-top:1px solid var(--line);padding-block:var(--space-2)}h4,p,ul,dd{margin:0}h4{font-size:var(--el-font-size-base);font-weight:var(--fw-medium)}
ul{list-style:none;padding:0}li{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2);padding-block:var(--space-1)}
li span{margin-right:auto;color:var(--muted)}li strong,dd{font-family:var(--el-font-family-number);font-variant-numeric:tabular-nums}
dl{display:grid;grid-template-columns:auto 1fr;gap:var(--space-3)}dd{text-align:right;overflow-wrap:anywhere}
</style>
