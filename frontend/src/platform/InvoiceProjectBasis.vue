<script setup lang="ts">
/** 开票表单和单据详情共用同月项目依据。只读查询不改变票面金额或已采用的结算版本。 */
import { onUnmounted, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from './api'
import { formatDecimal } from '../shared/decimal'

const props = defineProps<{projectId:number; month:string}>()
const fields = {project_code:'项目编号',actual_gsv:'实际 GSV（元）',penalty_amount:'项目扣罚（元）',
  recognized_income:'确认收入（元）',income_status:'结算收入状态',received_amount:'已回款（元）',
  remaining_amount:'剩余应收（元）',payment_status:'回款状态',invoice_status:'开票状态',
  effective_invoice_amount:'关联结算有效开票净额（元）',remaining_invoice_amount:'剩余应开（元）',
  independent_invoice_amount:'独立开票净额（元）',ad_spend_amount:'已确认千川费用（元）',
  operating_income_amount:'本月最终结款收入（元）'} as const
type Segment = {starts_on:string; ends_on:string; revision_no?:number; base_service_fee?:string|null;
  commission_percent?:string|null; coverage_issue:'MISSING_TERMS'|'OVERLAPPING_TERMS'|null}
type Source = {source_type:string; source_id?:number; source_resource?:string; revision_no?:number; document_no?:string;
  source_reference?:string; settlement_no?:string; issued_on?:string; ad_spend_amount?:string}
type Basis = {period_month:string; payment_as_of:string; amounts_and_status:Partial<Record<keyof typeof fields,string|null>>;
  contract_segments?:Segment[]; sources?:Source[]}
const expanded=ref(false), busy=ref(false), failure=ref(''), basis=ref<Basis>()
const originalPaths:Record<string,string> = {'finance.invoice':'invoices','finance.income':'income','finance.manual_expense':'manual-expenses'}
const originalLabels:Record<string,string> = {settlement_no:'结算单号',settled_at:'实际结款时间',settlement_amount:'实际结款（元）',
  invoice_no:'发票号码',issued_on:'实际开票日',gross_amount:'票面金额（元）',voucher_no:'凭据号',voucher_line:'凭据行号',
  amount:'费用金额（元）',source_reference:'原单依据',revision_no:'版本'}
const activeSource=ref<Source>(), original=ref<Record<string,unknown>>(), sourceError=ref(''), sourceBusy=ref(false)
function showValue(key:string, value:unknown, empty:string) {
  if (key === 'actual_gsv' || key === 'recognized_income' || key === 'amount' || key.endsWith('_amount')) {
    return formatDecimal(value, { empty })
  }
  return value ?? empty
}
let originalGeneration=0
let generation=0
function reset(){
  ++generation
  closeSource()
  expanded.value=false; busy.value=false; failure.value=''; basis.value=undefined
}
function closeSource(){
  ++originalGeneration
  activeSource.value=undefined; original.value=undefined; sourceError.value=''; sourceBusy.value=false
}
async function openSource(row:Source){
  closeSource()
  const path=originalPaths[row.source_resource ?? '']
  if (!path || !row.source_id) return
  const token=originalGeneration
  activeSource.value=row; sourceBusy.value=true
  try{
    const data=await request<Record<string,unknown>>('/api/finance/'+path+'/'+row.source_id+'/')
    if(token===originalGeneration) original.value=data
  }catch(cause){ if(token===originalGeneration) sourceError.value=errorMessage(cause) }
  finally{ if(token===originalGeneration) sourceBusy.value=false }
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
      <p class="hint">回款截至 {{basis.payment_as_of}}。确认收入取结算业务月，本月最终结款收入取实际结款日。开票进度包含原单后来确认的冲红和重开。</p>
      <dl class="facts">
        <template v-for="(label,key) in fields" :key="key"><div v-if="Object.hasOwn(basis.amounts_and_status,key)">
          <dt>{{label}}</dt><dd>{{ showValue(key, basis.amounts_and_status[key], '暂无确认值') }}</dd></div></template>
      </dl>
      <p v-if="!Object.keys(basis.amounts_and_status).length && !basis.contract_segments?.length" role="status">当前没有可显示的项目依据。</p>
      <template v-if="basis.contract_segments?.length"><h4>当月收费条款</h4>
        <article v-for="part in basis.contract_segments" :key="part.starts_on">
          <p>{{part.starts_on}} 至 {{part.ends_on}}<span v-if="part.revision_no"> · 第 {{part.revision_no}} 版</span></p>
          <p v-if="part.coverage_issue">{{part.coverage_issue==='MISSING_TERMS' ? '该期间缺少已确认条款' : '该期间有重叠条款，待核对'}}</p>
          <dl v-else class="facts">
            <div v-if="Object.hasOwn(part,'base_service_fee')"><dt>基础服务费（元）</dt><dd>{{formatDecimal(part.base_service_fee, { empty: '未约定' })}}</dd></div>
            <div v-if="Object.hasOwn(part,'commission_percent')"><dt>合同佣金率</dt><dd>{{part.commission_percent==null ? '未约定比例' : formatDecimal(part.commission_percent)+'%'}}</dd></div>
          </dl>
        </article>
      </template>
      <template v-if="basis.sources?.length"><h4>经营原单</h4><ul>
        <li v-for="(row,index) in basis.sources" :key="index">{{row.source_type}} · {{row.document_no || row.source_reference || (row.source_id ? '#'+row.source_id : '')}}<span v-if="row.revision_no"> · 第 {{row.revision_no}} 版</span>
          <span v-if="row.settlement_no"> · 结算 {{row.settlement_no}}</span><span v-if="row.issued_on"> · {{row.issued_on}}</span>
          <span v-if="row.ad_spend_amount"> · {{formatDecimal(row.ad_spend_amount)}} 元</span>
          <a-button v-if="row.source_id && originalPaths[row.source_resource ?? '']" size="small" type="link"
            :aria-expanded="activeSource===row" @click="activeSource===row ? closeSource() : openSource(row)">{{activeSource===row ? '收起原单' : '查看原单'}}</a-button>
          <template v-if="activeSource===row"><p v-if="sourceBusy" role="status">正在读取原单…</p>
            <p v-else-if="sourceError" role="alert">{{sourceError}} <a-button size="small" @click="openSource(row)">重试</a-button></p>
            <dl v-else-if="original" class="facts"><template v-for="(label,key) in originalLabels" :key="key"><div v-if="Object.hasOwn(original,key)">
              <dt>{{label}}</dt><dd>{{showValue(key, original[key], '未登记')}}</dd></div></template></dl>
          </template>
        </li>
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
