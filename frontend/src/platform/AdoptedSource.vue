<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import {request,errorMessage} from './api'
import {labels} from './businessResources'
import {formatDecimal} from '../shared/decimal'
import {sourceTitle} from './adoptedFields'
const props=defineProps<{path:string,field:string,row:Record<string,any>}>()
type Source={label:string,fields:Record<string,unknown>}
const docs=ref<Source[]|null>(null),busy=ref(false),error=ref(''),opened=ref(false)
const value=computed(()=>props.row[props.field])
const url=computed(()=>'/api'+props.path+'/'+props.row.id+'/sources/'+props.field+'/'+
  (props.path==='/pm/close-reviews'?'?period_month='+String(props.row.period_month).slice(0,7):''))
const title=computed(()=>{
  const month=String(props.row.period_month??'').slice(0,7)
  let result=[month,sourceTitle(props.path,props.field)].filter(Boolean).join(' ')
  if(typeof props.row.source_revisions?.[props.field]==='number')result+=' · 第 '+props.row.source_revisions[props.field]+' 版'
  if(props.field==='allocation_batch_id' && props.row.allocated_amount!=null)result+=' · '+formatDecimal(props.row.allocated_amount)+' 元'
  if(props.field==='cost_id' && typeof props.row.cost_version==='number')result+=' · 第 '+props.row.cost_version+' 版'
  const count=new Set(String(value.value).split(/[；、]/).filter(Boolean)).size
  if(count>1)result+=' · '+count+' 笔'
  return result
})
let generation=0
watch([url,value],()=>{generation++;docs.value=null;busy.value=false;error.value='';opened.value=false})
async function toggle(){
  opened.value=!opened.value
  if(!opened.value || docs.value || busy.value)return
  const token=++generation
  busy.value=true;error.value=''
  try{const result=await request<{documents:Source[]}>(url.value);if(token===generation)docs.value=result.documents}
  catch(e){if(token===generation)error.value=errorMessage(e)}
  finally{if(token===generation)busy.value=false}
}
const names:Record<string,string>={revision_no:'版本',revision:'归属版本',batch_revision:'工资版本',result_version:'绩效版本',result_kind:'绩效类别',business_month:'业务月',period_month:'所属月',source_reference:'原始依据',cost_month:'成本月',performance_month:'业绩月'}
function display(key:string,v:unknown){
  if(v==='***')return '信息受限'
  if(['period_month','business_month','business_period_month'].includes(key))return String(v).slice(0,7)
  if(['revision_no','batch_revision','result_version'].includes(key))return '第 '+v+' 版'
  if(key==='unit_code')return ({DAY:'日',HOUR:'小时',SESSION:'场'} as Record<string,string>)[String(v)]??v
  if(key.endsWith('amount') || ['base_cost','sales_expense'].includes(key))return formatDecimal(v)+' 元'
  return v
}
</script>
<template>
  <span v-if="value==null || value===''">—</span>
  <span v-else-if="value==='***'">信息受限</span>
  <span v-else-if="typeof row.id!=='number'">{{title}}</span>
  <div v-else class="source-document">
    <button type="button" :aria-expanded="opened" @click.stop="toggle">{{title}}</button>
    <div v-if="opened" class="documents" aria-live="polite">
      <span v-if="busy">正在读取原单…</span><span v-else-if="error">{{error}}</span>
      <span v-else-if="!docs?.length">当前没有可核对的原单明细</span>
      <article v-for="(d,i) in docs" :key="i"><strong>{{d.label}}</strong>
        <dl><template v-for="(v,k) in d.fields" :key="k"><dt>{{names[k]??labels[k]??k}}</dt><dd>{{display(String(k),v)}}</dd></template></dl>
      </article>
    </div>
  </div>
</template>
<style scoped>
.source-document{max-width:26rem;white-space:normal}.source-document button{background:none;border:0;color:var(--el-color-primary,#165dff);font:inherit;cursor:pointer;text-align:left;padding:3px 0}
.documents{margin-top:.4rem;border-inline-start:2px solid var(--line,#dee3eb);padding:.5rem;overflow-wrap:anywhere}.documents article+article{margin-top:.65rem}.documents dl{display:grid;grid-template-columns:auto 1fr;gap:.15rem .65rem;margin:.25rem 0}.documents dd{margin:0}.documents dt{color:var(--text-muted,#596777)}
</style>
