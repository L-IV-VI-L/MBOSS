<script setup lang="ts">
import AdoptedSource from './AdoptedSource.vue'
/** 经办人按实际费用行核对用途；项目、月份和来源版本从本次核对结果取得。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { errorMessage, request } from './api'
import { temporaryFailure } from './refresh'

const props = defineProps<{version:number; month:string;latestDigest?:string;latestResult?:number|null}>()
const emit = defineEmits<{close:[]; saved:[]}>()
const uses = {business_expense_ids:'主营成本',management_expense_ids:'管理费用',sales_expense_ids:'销售费用'} as const
type Use = keyof typeof uses
const labels = {selected_income_amount:'采用收入',business_cost:'主营业务成本',labor_cost:'人工成本',
  management_cost:'管理费用',sales_expense:'销售费用',total_cost:'总成本',profit_amount:'项目利润'} as const
type Amounts = Partial<Record<keyof typeof labels,string>>
type Expense = {id:number; document:string; line:string; revision:number; category:string; assignment:string; amount:string; payment:string; fixed_field?:Use}
type Review = {project_name?:string; period_month:string; income_basis?:string; labor_basis?:string; source_issue?:string;
  expense_lines?:Expense[]; monthly_costs?:{base_cost?:string;sales_expense?:string};
  manager_sales_report?:{amount:string; revision?:number; reference?:string};
  cost_entry?:{expense_percent:string|null; variable_cost?:string|null; total_cost?:string|null};
  source_digest?:string; base_result_id?:number|null; can_preview_amounts?:boolean; actions:string[]; action_fields?:{close_month?:string[]}}
const review = ref<Review>(), selected = ref<Record<number,Use>>({})
const changed=computed(()=>!!review.value && (
  props.latestDigest!==undefined && props.latestDigest!==review.value.source_digest ||
  props.latestResult!==undefined && props.latestResult!==review.value.base_result_id))
const treatment = ref(''), checked = ref(false), reason = ref('')
const error = ref(''), busy = ref(false), saving = ref(false)
const writable = computed(()=>review.value?.action_fields?.close_month ?? [])
const choices = computed(()=>(Object.keys(uses) as Use[]).filter(field=>writable.value.includes(field)))
const correction = computed(()=>Number.isSafeInteger(review.value?.base_result_id))
const canCorrect = computed(()=>writable.value.includes('base_result_id') && writable.value.includes('change_reason'))
const classified = computed(()=>!changed.value && !!review.value?.actions.includes('close_month') && !!review.value.source_digest &&
  !!review.value.expense_lines?.every(row=>choices.value.includes(selected.value[row.id])) && !!treatment.value)
const ready = computed(()=>classified.value && (!correction.value || (canCorrect.value && !!reason.value.trim())))
const amounts = ref<Amounts>(), previewing = ref(false)
let previewGeneration=0
// 即使改回原选项，也丢弃修改前仍在途的试算响应。
watch([selected,treatment,review],()=>{
  ++previewGeneration
  amounts.value=undefined
  previewing.value=false
},{deep:true,flush:'sync'})
// 分类或销售费用处理变更后，经办人须重新确认这份清单。
watch([selected,treatment,reason],()=>{checked.value=false},{deep:true,flush:'sync'})
const complete = computed(()=>ready.value && checked.value)
const endpoint = computed(()=>'/api/pm/close-reviews/'+props.version+'/')
let generation=0

async function read(preserve=false) {
  const token=++generation
  const previous=preserve?{...selected.value}:{}
  busy.value=true
  saving.value=false
  if(!preserve){review.value=undefined;selected.value={};treatment.value='';reason.value=''}
  checked.value=false
  error.value=''
  try {
    const result=await request<Review>(endpoint.value+'?'+new URLSearchParams({period_month:props.month}))
    if(token!==generation) return
    review.value=result
    selected.value={}
    for(const row of result.expense_lines ?? []) {
      const choice=row.fixed_field || previous[row.id]
      if(choice && (row.fixed_field || choices.value.includes(choice)))selected.value[row.id]=choice
    }
    if(!canCorrect.value)reason.value=''
  } catch(err) { if(token===generation){error.value=errorMessage(err);if(!temporaryFailure(err))review.value=undefined} }
  finally { if(token===generation) busy.value=false }
}

function selection(data:Review) {
  const body:Record<string,unknown>={period_month:data.period_month,source_digest:data.source_digest,
    sales_treatment:treatment.value}
  for(const field of choices.value) {
    const ids=data.expense_lines!.filter(row=>selected.value[row.id]===field).map(row=>row.id)
    if(ids.length) body[field]=ids
  }
  return body
}

async function preview() {
  const data=review.value
  if(!data?.can_preview_amounts || !classified.value || previewing.value || saving.value) return
  const token=++previewGeneration
  previewing.value=true
  try {
    const result=await request<{amounts:Amounts}>(endpoint.value+'preview/','POST',selection(data))
    if(token===previewGeneration) amounts.value=result.amounts
  } catch(err) {
    if(token===previewGeneration) {
      error.value=errorMessage(err)
      review.value=undefined
    }
  } finally { if(token===previewGeneration) previewing.value=false }
}

async function confirm() {
  const data=review.value, token=generation
  if(!data || !complete.value || saving.value || previewing.value) return
  saving.value=true
  const body={...selection(data),cost_scope:'CHECKED'}
  if(correction.value) Object.assign(body,{base_result_id:data.base_result_id,change_reason:reason.value.trim()})
  try {
    await request(endpoint.value+'close_month/','POST',body)
    if(token!==generation) return
    message.success('项目月结已确认')
    emit('saved')
  } catch(err) {
    if(token===generation) {
      error.value=errorMessage(err)
      review.value=undefined
    }
  } finally { if(token===generation) saving.value=false }
}
watch(()=>[props.version,props.month],()=>read(),{immediate:true})
onUnmounted(()=>{++generation; ++previewGeneration})
</script>

<template>
  <a-modal open title="确认项目月结" :width="680" ok-text="确认月结" cancel-text="取消"
    :ok-button-props="{disabled:!complete || busy || previewing}" :cancel-button-props="{disabled:saving}" :confirm-loading="saving"
    :mask-closable="false" :closable="!saving" :keyboard="!saving" @ok="confirm" @cancel="emit('close')">
    <p v-if="busy" role="status">正在读取项目当月来源…</p>
    <a-alert v-if="error" type="error" :message="error" show-icon role="alert">
      <template #action><a-button size="small" @click="read(true)">重新核对来源</a-button></template>
    </a-alert>
    <p v-if="changed" role="status">月结依据已更新，当前填写内容已保留。 <a-button size="small" @click="read(true)">查看新版</a-button></p>
    <div v-if="review" class="close-form">
      <h3>{{review.project_name}} · {{month}}</h3>
      <dl class="sources">
        <template v-if="review.income_basis"><dt>确认结算</dt><dd><AdoptedSource path="/pm/close-reviews" field="income_basis" :row="review"/></dd></template>
        <template v-if="review.labor_basis"><dt>人工分摊批次</dt><dd><AdoptedSource path="/pm/close-reviews" field="labor_basis" :row="review"/></dd></template>
        <template v-if="review.monthly_costs?.base_cost != null"><dt>月度基础成本</dt><dd>{{review.monthly_costs.base_cost}} 元</dd></template>
        <template v-if="review.cost_entry?.expense_percent != null"><dt>GSV 支出比例</dt><dd>{{review.cost_entry.expense_percent}}%</dd></template>
        <template v-if="review.cost_entry?.variable_cost != null"><dt>按 GSV 计算的支出</dt><dd>{{review.cost_entry.variable_cost}} 元</dd></template>
        <template v-if="review.cost_entry?.total_cost != null"><dt>基础成本与比例支出合计</dt><dd>{{review.cost_entry.total_cost}} 元</dd></template>
        <template v-if="review.monthly_costs?.sales_expense != null"><dt>月度销售费用</dt><dd>{{review.monthly_costs.sales_expense}} 元</dd></template>
      </dl>
      <section v-if="review.manager_sales_report" class="sales-reference" aria-label="部门经理销售费用汇总">
        <h4>部门经理销售费用汇总</h4>
        <p><strong>{{review.manager_sales_report.amount}} 元</strong><span v-if="review.manager_sales_report.revision"> · 第 {{review.manager_sales_report.revision}} 版</span></p>
        <p v-if="review.manager_sales_report.reference">{{review.manager_sales_report.reference}}</p>
        <small>汇总用于对账。项目利润按本次月结采用的财务来源计算。</small>
      </section>
      <template v-if="review.actions.includes('close_month')">
        <h4>费用用途</h4>
        <p v-if="!review.expense_lines?.length">当月没有需要逐行分类的费用。</p>
        <div v-for="row in review.expense_lines" :key="row.id" class="expense">
          <div class="source"><strong>{{row.category}} · {{row.amount}} 元</strong><span>{{row.assignment}} · {{row.document}} · 行 {{row.line}} · V{{row.revision}}</span>
            <span v-if="row.payment">{{row.payment}}</span></div>
          <div v-if="row.fixed_field" class="fixed">{{uses[row.fixed_field]}}<small>财务已定用途</small>
            <small v-if="!choices.includes(row.fixed_field)" role="status">当前账号缺少该用途写权</small></div>
          <label v-else>月结用途
            <select v-model="selected[row.id]" :aria-label="row.document+' 行 '+row.line+' 月结用途'" :disabled="saving">
              <option disabled :value="undefined">选择用途</option>
              <option v-for="field in choices" :key="field" :value="field">{{uses[field]}}</option>
            </select>
          </label>
        </div>
        <label>销售费用处理
          <select v-model="treatment" :disabled="saving">
            <option value="" disabled>请选择</option><option value="INCLUDE">计入总成本</option><option value="EXCLUDE">单列销售费用</option>
          </select>
        </label>
        <section v-if="review.can_preview_amounts" class="estimate" aria-label="月结试算">
          <a-button :disabled="!classified || saving" :loading="previewing" @click="preview">试算成本和利润</a-button>
          <div aria-live="polite">
            <dl v-if="amounts" class="amounts">
              <template v-for="(label,key) in labels" :key="key">
                <div v-if="amounts[key] !== undefined"><dt>{{label}}</dt><dd>{{amounts[key]}} 元</dd></div>
              </template>
            </dl>
          </div>
        </section>
        <p v-if="correction && !canCorrect" role="status">当前账号缺少更正本版月结所需的权限。</p>
        <label v-if="correction && canCorrect">更正说明
          <a-textarea v-model:value="reason" :disabled="saving" :maxlength="255" />
        </label>
        <a-checkbox v-model:checked="checked" :disabled="saving || !ready">已逐项核对本月主营、管理及销售费用</a-checkbox>
      </template>
      <p v-else role="status">当前无法确认月结。{{review.source_issue}}</p>
    </div>
  </a-modal>
</template>
<style scoped>
.close-form{display:grid;gap:12px}.close-form h3,.close-form h4,.close-form p,.sources{margin:0}
.sources{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 12px}.sources dd{margin:0;overflow-wrap:anywhere}
.sources dt,.source span,.fixed small{color:var(--muted)}.expense{border-bottom:1px solid var(--line);padding:4px 0 12px;display:grid;grid-template-columns:minmax(0,1fr) minmax(130px,auto);gap:8px}
.source,.fixed,.close-form label:not(.ant-checkbox-wrapper){display:grid;gap:4px}.source{overflow-wrap:anywhere}.source strong{font-variant-numeric:tabular-nums}
.sales-reference{display:grid;gap:4px;border-top:1px solid var(--line);padding-top:10px;overflow-wrap:anywhere}
.sales-reference small,.sales-reference span{color:var(--muted)}
.close-form select{width:100%;min-height:36px;background:var(--surface);border:1px solid #a6b2c3;border-radius:6px;padding:4px 8px;color:inherit}
.estimate .amounts{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px 16px;margin:12px 0 0;padding:12px;border:1px solid var(--line);border-radius:6px}
.amounts dt{color:var(--muted)}.amounts dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
@media(max-width:560px){.expense{grid-template-columns:minmax(0,1fr)}.close-form select{min-height:40px}}
</style>
