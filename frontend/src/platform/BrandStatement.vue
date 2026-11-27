<script setup lang="ts">
/** 品牌确认与更正使用同一项目、业务月和月报基线，金额按十进制原文提交。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { display } from './businessResources'

type Report = {period_month:string; in_period:boolean; editable:boolean; has_statement:boolean; final_gsv:string|null;
  reference?:string; received_on?:string; revision_no?:number; total_gmv?:string|null; implied_refund_rate?:string|null; baseline?:number}
const props = defineProps<{projectId:number}>()
const month = ref(''), report = ref<Report>(), error = ref(''), loading = ref(false), saving = ref(false)
const editing = ref(false), amount = ref(''), reference = ref(''), received = ref('')
const key = ref(''), generation = ref(0)
const endpoint = computed(()=>'/api/pm/projects/'+props.projectId+'/brand-statements/')
const active = computed(()=>report.value?.period_month===month.value ? report.value : undefined)
const valid = computed(()=>/^\d{1,16}(?:\.\d{1,6})?$/.test(amount.value.trim()) && !!reference.value.trim() && reference.value.trim()!==active.value?.reference && !!received.value)
function money(value:string) {
  // 原值最多含十六位整数，直接格式化十进制字符串以保留精度。
  const [whole, decimals=''] = value.split('.')
  const fraction = decimals.replace(/0+$/, '')
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')+(fraction?'.'+fraction:'')+' 元'
}

async function read(selected:string) {
  const token = ++generation.value
  report.value=undefined
  error.value=''
  loading.value=true
  editing.value=false
  try {
    const value = await request<Report>(endpoint.value+(selected?'?'+new URLSearchParams({period_month:selected}):''))
    if(token===generation.value) {report.value=value; month.value=value.period_month}
  } catch(err) {if(token===generation.value) error.value=errorMessage(err)}
  finally {if(token===generation.value) loading.value=false}
}
function begin() {
  if(!active.value?.editable) return
  amount.value=''
  reference.value=''
  received.value=''
  key.value=crypto.randomUUID()
  editing.value=true
}
async function save() {
  const row=active.value, token=generation.value
  if(!row?.editable || saving.value || !valid.value) return
  saving.value=true
  error.value=''
  try {
    await request(endpoint.value+'register/','POST',{statement_month:row.period_month, statement_amount:amount.value.trim(),
      statement_received:received.value, statement_reference:reference.value.trim(), statement_baseline:row.baseline},key.value)
    if(token===generation.value) {message.success('品牌对账单已登记'); await read(row.period_month)}
  } catch(err) {
    if(token===generation.value) {
      error.value=errorMessage(err)
      if(err instanceof ApiError && [400,403].includes(err.status)) {editing.value=false; report.value=undefined}
    }
  } finally {saving.value=false}
}
watch(()=>props.projectId,()=>read(''),{immediate:true})
onUnmounted(()=>{++generation.value})
</script>

<template>
  <section class="brand-statement" aria-label="品牌月度对账">
    <form class="row" @submit.prevent="read(month)">
      <label>业务月份<a-input v-model:value="month" type="month" required :disabled="saving || editing || loading" /></label>
      <a-button html-type="submit" :disabled="saving || editing || loading">查询</a-button>
    </form>
    <p v-if="loading" role="status">正在读取月报…</p>
    <a-alert v-if="error" type="error" :message="error" role="alert" show-icon />
    <template v-if="active">
      <p v-if="!active.in_period" role="status">该月没有有效项目版本。</p>
      <template v-else>
        <dl>
          <dt>最终 GSV</dt><dd><strong>{{ active.final_gsv==null?'未登记':money(active.final_gsv) }}</strong></dd>
          <template v-if="'total_gmv' in active"><dt>支付 GMV</dt><dd>{{ active.total_gmv==null?'待核对':money(active.total_gmv) }}</dd></template>
          <template v-if="'implied_refund_rate' in active"><dt>月度退款率</dt><dd>{{ display('implied_refund_rate', active.implied_refund_rate) }}</dd></template>
          <template v-if="active.reference"><dt>品牌账单</dt><dd>{{ active.reference }}</dd></template>
          <template v-if="active.received_on"><dt>收单日</dt><dd>{{ active.received_on }}</dd></template>
          <template v-if="active.revision_no"><dt>月报版本</dt><dd>V{{ active.revision_no }}</dd></template>
        </dl>
        <p v-if="!active.has_statement && active.final_gsv!=null">此金额取自既有月报，本月尚未登记品牌对账单。</p>
        <a-button v-if="active.editable && !editing" type="primary" @click="begin">{{ active.has_statement?'登记品牌更正单':'登记品牌对账单' }}</a-button>
        <form v-if="editing" class="editor" @submit.prevent="save">
          <label>品牌确认的最终 GSV（元）<a-input v-model:value="amount" inputmode="decimal" required :disabled="saving" /></label>
          <label>{{ active.has_statement?'品牌更正单号及版本':'品牌对账单号及版本' }}<a-input v-model:value="reference" required :maxlength="255" :disabled="saving" /></label>
          <p v-if="active.reference && reference.trim()===active.reference" role="alert">请填品牌更正单的单号或新版本。</p>
          <label>收单日期<a-input v-model:value="received" type="date" required :min="active.received_on || active.period_month+'-01'" :disabled="saving" /></label>
          <p v-if="active.has_statement">按更正单填写该月的完整金额，原月报可在月度经营指标中回查。</p>
          <div class="row"><a-button :disabled="saving" @click="editing=false">取消</a-button>
            <a-button type="primary" html-type="submit" :loading="saving" :disabled="!valid">确认登记</a-button></div>
        </form>
      </template>
    </template>
  </section>
</template>
<style scoped>
.brand-statement{display:grid;gap:16px;max-width:600px;min-width:0}.row{display:flex;flex-wrap:wrap;align-items:end;gap:8px}
label,.editor{display:grid;gap:6px}.editor{gap:12px}.editor .row{justify-content:flex-end}
dl{margin:0;display:grid;grid-template-columns:auto minmax(0,1fr);gap:8px 16px}dd,p{margin:0}dd{overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
dt,p{color:var(--muted)}strong{font-size:20px}.brand-statement>button{justify-self:start}
</style>
