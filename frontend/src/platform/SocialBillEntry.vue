<script setup lang="ts">
/** 一张实际账单按险种横向核对个人和单位金额；小计按整数分计算。 */
import { computed, reactive, ref } from 'vue'
import { ApiError, errorMessage, request } from './api'

const props = defineProps<{url:string;month:string;prior?:{id:number;version:number;reference:string|null;
  contribution_base:string|null;personal:string|null;employer:string|null;
  items:{insurance:string;payer:string;insurance_code:string;payer_code:string;amount:string}[]}}>()
const emit = defineEmits<{saved:[];cancel:[];denied:[message:string];saving:[value:boolean]}>()
const insurances = [{code:'PENSION',name:'养老'}, {code:'MEDICAL',name:'医疗'}, {code:'UNEMPLOYMENT',name:'失业'}]
const payers = [{code:'PERSONAL',name:'个人'}, {code:'EMPLOYER',name:'单位'}]
const amounts = reactive<Record<string,Record<string,string>>>({PERSONAL:{}, EMPLOYER:{}})
for (const item of props.prior?.items ?? []) {
  if (amounts[item.payer_code] && insurances.some(i=>i.code===item.insurance_code))
    amounts[item.payer_code][item.insurance_code] = item.amount
}
const reference = ref(props.prior?.reference ?? ''), base = ref(props.prior?.contribution_base ?? ''), reason = ref('')
const busy = ref(false), error = ref(''), key = crypto.randomUUID()
const valid = (value:string) => /^\d{1,16}(?:\.\d{1,2})?$/.test(value)
const totals = computed(()=>Object.fromEntries(payers.map(payer => {
  let cents = BigInt(0)
  for (const {code} of insurances) {
    const value = amounts[payer.code][code]
    if (!valid(value)) return [payer.code, '待填齐']
    const [whole, fraction=''] = value.split('.')
    cents += BigInt(whole + fraction.padEnd(2,'0'))
  }
  return [payer.code, String(cents / BigInt(100))+'.'+String(cents % BigInt(100)).padStart(2,'0')]
})))
async function save() {
  if (busy.value) return
  error.value = ''
  if (!reference.value.trim()) {error.value='请填写账单号或其他可追溯依据。';return}
  if (base.value && !valid(base.value)) {error.value='请核对缴费基数，金额最多两位小数。';return}
  for (const payer of payers) {
    for (const insurance of insurances) {
      if (!valid(amounts[payer.code][insurance.code])) {
        error.value='请填写'+payer.name+insurance.name+'的实际金额，账单为零时填 0，最多两位小数。';return
      }
    }
    if (!valid(totals.value[payer.code])) {error.value=payer.name+'合计超出金额范围，请核对账单。';return}
  }
  if (props.prior && !reason.value.trim()) {error.value='请填写更正原因。';return}
  busy.value=true;emit('saving',true)
  try {
    await request(props.url,'POST',{month:props.month,reference:reference.value.trim(),amounts,
      contribution_base:base.value || null, predecessor:props.prior?.id ?? null,reason:reason.value.trim() || null},key)
    emit('saved')
  } catch (err) {
    if (err instanceof ApiError && [401,403].includes(err.status)) emit('denied',errorMessage(err))
    else error.value=err instanceof ApiError && err.status===400
      ? '登记未通过，请核对金额与账单依据。若版本已更新，请返回并重新读取。' : errorMessage(err)
  } finally {busy.value=false;emit('saving',false)}
}
</script>
<template>
  <form class="entry" aria-label="社保账单录入" @input="error=''" @submit.prevent="save">
    <h3>{{prior?'更正版本 '+prior.version:'登记社保账单'}}</h3>
    <template v-if="prior">
      <p>请按更正后的实际账单核齐六项。保存后生成新草稿，确认后生效。</p>
      <details><summary>核对原账单</summary>
        <p>个人合计 {{prior.personal??'未登记'}} · 单位合计 {{prior.employer??'未登记'}}（元）</p>
        <ul v-if="prior.items.length"><li v-for="item in prior.items" :key="item.payer_code+item.insurance_code">
          {{item.payer}} · {{item.insurance}} {{item.amount}} 元</li></ul>
      </details>
    </template>
    <label>账单依据<a-input v-model:value="reference" :maxlength="255" :disabled="busy" placeholder="账单号或其他可追溯依据" /></label>
    <label>缴费基数（选填，元）<a-input v-model:value="base" :disabled="busy" inputmode="decimal" /></label>
    <table><caption>实际缴费金额（元）</caption><thead><tr><th scope="col">险种</th>
      <th v-for="p in payers" :key="p.code" scope="col">{{p.name}}</th></tr></thead>
      <tbody><tr v-for="i in insurances" :key="i.code"><th scope="row">{{i.name}}</th>
        <td v-for="p in payers" :key="p.code"><a-input v-model:value="amounts[p.code][i.code]"
          :aria-label="p.name+i.name" :disabled="busy" inputmode="decimal" /></td></tr></tbody>
      <tfoot><tr><th scope="row">合计</th><td v-for="p in payers" :key="p.code">{{totals[p.code]}}</td></tr></tfoot>
    </table>
    <label v-if="prior">更正原因<a-textarea v-model:value="reason" :maxlength="4000" :disabled="busy" :rows="2" /></label>
    <a-alert v-if="error" :message="error" type="error" show-icon role="alert"/>
    <div class="actions"><a-button :disabled="busy" @click="emit('cancel')">返回账单</a-button>
      <a-button type="primary" html-type="submit" :loading="busy">保存草稿</a-button></div>
  </form>
</template>
<style scoped>
.entry{display:grid;gap:12px;margin-top:16px}.entry h3,.entry p{margin:0}
label{display:grid;gap:4px}table{width:100%;table-layout:fixed;border-collapse:collapse}
caption{text-align:left;caption-side:top;color:var(--ink);font-weight:600;padding-bottom:8px}
th,td{text-align:right;padding:4px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
th:first-child{text-align:left;width:22%}tfoot{border-top:1px solid var(--line);font-weight:600}
td input{text-align:right}.actions{display:flex;gap:8px;justify-content:flex-end}
</style>
