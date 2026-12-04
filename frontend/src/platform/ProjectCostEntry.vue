<script setup lang="ts">
/** 按当前项目月保存基础成本和比例，输入时用整数运算展示与服务端相同的分位舍入。 */
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { request, errorMessage } from './api'
import { cents, money } from '../shared/money'
import { displayYuan, microYuan } from './pages/selfGsv'

const props=defineProps<{version:number; month:string}>()
const emit=defineEmits<{close:[]; saved:[]}>()
type Entry={finance_version:number; base_cost:string|null; expense_percent:string|null; cost_reference:string; project_gsv?:string|null}
const entry=ref<Entry>(), project=ref(''), base=ref(''), percent=ref(''), reference=ref('')
const loading=ref(true), saving=ref(false), error=ref('')
const endpoint='/api/pm/close-reviews/'+props.version+'/'
const variable=computed(()=>{
  const rate=microYuan(percent.value)
  if(rate===null) return null
  if(rate===0n) return 0n
  const gsv=microYuan(entry.value?.project_gsv ?? '')
  // GSV 与百分数均放大百万倍，两者相乘再换算为分，分母为 10 的 12 次方。
  return gsv===null ? null : (gsv*rate+500000000000n)/1000000000000n
})
const total=computed(()=>{
  const fixed=cents(base.value)
  return fixed===undefined || variable.value===null ? null : fixed+variable.value
})
const canSave=computed(()=>!!entry.value && (cents(base.value) ?? -1n)>=0n
  && /^\d{1,6}(?:\.\d{1,6})?$/.test(percent.value) && !!reference.value.trim())
async function load() {
  loading.value=true; error.value=''
  try {
    const data=await request<{project_name?:string; actions:string[]; cost_entry?:Entry}>(endpoint+'?period_month='+props.month)
    if(!data.cost_entry || !data.actions.includes('register_cost')) throw new Error('当前账号没有该项目月份的成本登记权限。')
    entry.value=data.cost_entry; project.value=data.project_name ?? ''
    base.value=data.cost_entry.base_cost ?? ''; percent.value=data.cost_entry.expense_percent ?? ''; reference.value=data.cost_entry.cost_reference
  } catch(e) { entry.value=undefined; error.value=errorMessage(e) }
  finally {loading.value=false}
}
async function save() {
  if(!canSave.value || !entry.value || saving.value) return
  saving.value=true; error.value=''
  try {
    await request(endpoint+'register_cost/','POST',{period_month:props.month,finance_version:entry.value.finance_version,
      base_cost:base.value,expense_percent:percent.value,cost_reference:reference.value.trim()})
    message.success('已保存主营成本'); emit('saved')
  } catch(e) {error.value=errorMessage(e)}
  finally {saving.value=false}
}
onMounted(load)
</script>
<template>
  <a-modal open title="登记主营成本" :width="510" ok-text="保存成本" cancel-text="取消" :mask-closable="false"
    :ok-button-props="{disabled:loading || !canSave}" :confirm-loading="saving" :closable="!saving" @cancel="!saving && emit('close')" @ok="save">
    <a-alert v-if="error" type="error" role="alert" :message="error" show-icon>
      <template #action><a-button type="link" size="small" @click="load">重新读取</a-button></template>
    </a-alert>
    <p v-if="loading" role="status">正在读取项目月度成本…</p>
    <div v-else-if="entry" class="cost-entry">
      <strong>{{project}} · {{month}}</strong>
      <div class="cost-inputs">
        <label>基础成本（元）<a-input v-model:value="base" inputmode="decimal" :maxlength="19" /></label>
        <label>支出比例（%）<a-input v-model:value="percent" inputmode="decimal" :maxlength="13" /></label>
      </div>
      <dl aria-live="polite">
        <div><dt>已确认项目 GSV</dt><dd>{{entry.project_gsv == null ? '暂无可用读数' : displayYuan(entry.project_gsv)+' 元'}}</dd></div>
        <div><dt>按 GSV 计算的支出</dt><dd>{{variable===null ? '待核算' : displayYuan(money(variable))+' 元'}}</dd></div>
        <div class="cost-total"><dt>主营成本合计</dt><dd>{{total===null ? '待核算' : displayYuan(money(total))+' 元'}}</dd></div>
      </dl>
      <label>登记依据<a-textarea v-model:value="reference" :rows="2" :maxlength="255" /></label>
    </div>
  </a-modal>
</template>
<style scoped>
.cost-entry,.cost-entry label{display:grid;gap:8px}.cost-entry{gap:16px}.cost-inputs{display:grid;gap:16px;grid-template-columns:1fr 1fr}
dl{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:4px 12px;margin:0}dl div{display:flex;justify-content:space-between;gap:12px;padding:8px 0}
dt{color:var(--muted)}dd{margin:0;font-variant-numeric:tabular-nums;text-align:right}.cost-total{border-top:1px solid var(--line);font-weight:600}
@media(max-width:400px){.cost-inputs{grid-template-columns:1fr;gap:12px}}
</style>
