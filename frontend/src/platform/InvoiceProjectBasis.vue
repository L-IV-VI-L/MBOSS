<script setup lang="ts">
/** 开票表单和单据详情共用同月项目依据。只读查询不改变票面金额或已采用的结算版本。 */
import { onUnmounted, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from './api'

const props = defineProps<{projectId:number; month:string}>()
const fields = {project_code:'项目编号',actual_gsv:'实际 GSV（元）',penalty_amount:'项目扣罚（元）',
  recognized_income:'确认收入（元）',income_status:'结算收入状态',received_amount:'已回款（元）',
  remaining_amount:'剩余应收（元）',payment_status:'回款状态'} as const
type Segment = {starts_on:string; ends_on:string; revision_no?:number; base_service_fee?:string|null;
  commission_percent?:string|null; coverage_issue:'MISSING_TERMS'|'OVERLAPPING_TERMS'|null}
type Source = {source_type:string; source_id:number; revision_no?:number; document_no?:string; source_reference?:string}
type Basis = {period_month:string; payment_as_of:string; amounts_and_status:Partial<Record<keyof typeof fields,string|null>>;
  contract_segments?:Segment[]; sources?:Source[]}
const expanded=ref(false), busy=ref(false), failure=ref(''), basis=ref<Basis>()
let generation=0
function reset(){
  ++generation
  expanded.value=false; busy.value=false; failure.value=''; basis.value=undefined
}
async function read(){
  const token=++generation
  expanded.value=true; busy.value=true; failure.value=''; basis.value=undefined
  try {
    const query=new URLSearchParams({period_month:props.month.slice(0,7)})
    const result=await request<Basis>('/api/finance/project-income/'+props.projectId+'/invoice-basis/?'+query)
    if(token===generation) basis.value=result
  } catch(cause) {
    if(token===generation) failure.value=cause instanceof ApiError && cause.status===403
      ? '当前账号无法查看该项目业务月的依据。' : errorMessage(cause)
  } finally { if(token===generation) busy.value=false }
}
watch(()=>[props.projectId,props.month],reset,{flush:'sync'})
onUnmounted(reset)
</script>
<template>
  <section class="invoice-basis" aria-label="业务月项目依据">
    <a-button :aria-expanded="expanded" @click="expanded ? reset() : read()">{{expanded ? '收起项目依据' : '查看业务月项目依据'}}</a-button>
    <p v-if="busy" role="status">正在读取该项目的业务月依据…</p>
    <p v-else-if="failure" role="alert">{{failure}} <a-button size="small" @click="read">重新读取</a-button></p>
    <div v-else-if="basis" class="basis-content">
      <h4>{{basis.period_month.slice(0,7)}} · 当前项目依据</h4>
      <p class="hint">回款截至 {{basis.payment_as_of}}，已回款按净核销金额计算。</p>
      <dl class="facts">
        <template v-for="(label,key) in fields" :key="key"><div v-if="Object.hasOwn(basis.amounts_and_status,key)">
          <dt>{{label}}</dt><dd>{{basis.amounts_and_status[key] ?? '暂无确认值'}}</dd></div></template>
      </dl>
      <p v-if="!Object.keys(basis.amounts_and_status).length && !basis.contract_segments?.length" role="status">当前没有可显示的项目依据。</p>
      <template v-if="basis.contract_segments?.length"><h4>当月收费条款</h4>
        <article v-for="part in basis.contract_segments" :key="part.starts_on">
          <p>{{part.starts_on}} 至 {{part.ends_on}}<span v-if="part.revision_no"> · 第 {{part.revision_no}} 版</span></p>
          <p v-if="part.coverage_issue">{{part.coverage_issue==='MISSING_TERMS' ? '该期间缺少已确认条款' : '该期间有重叠条款，待核对'}}</p>
          <dl v-else class="facts">
            <div v-if="Object.hasOwn(part,'base_service_fee')"><dt>基础服务费（元）</dt><dd>{{part.base_service_fee ?? '未约定'}}</dd></div>
            <div v-if="Object.hasOwn(part,'commission_percent')"><dt>合同佣金率</dt><dd>{{part.commission_percent==null ? '未约定比例' : part.commission_percent+'%'}}</dd></div>
          </dl>
        </article>
      </template>
      <template v-if="basis.sources?.length"><h4>经营原单</h4><ul>
        <li v-for="row in basis.sources" :key="row.source_type+row.source_id">{{row.source_type}} · {{row.document_no || row.source_reference || '#'+row.source_id}}<span v-if="row.revision_no"> · 第 {{row.revision_no}} 版</span></li>
      </ul></template>
    </div>
  </section>
</template>
<style scoped>
.invoice-basis{grid-column:1/-1;min-width:0;margin-block:8px}.basis-content{margin-top:8px;padding:12px;border:1px solid var(--line);border-radius:6px}
.invoice-basis p,.invoice-basis h4,.invoice-basis ul{margin:4px 0}.invoice-basis ul{padding-inline-start:20px}.invoice-basis h4:not(:first-child){margin-top:16px}
.facts{margin:8px 0;display:grid;grid-template-columns:repeat(auto-fit,minmax(min(140px,100%),1fr));gap:8px 12px}
.facts dt,.hint{color:var(--muted)}.facts dd{margin:0;font-variant-numeric:tabular-nums;font-weight:600}.basis-content{overflow-wrap:anywhere}
.basis-content article+article{border-top:1px solid var(--line);padding-top:6px}
</style>
