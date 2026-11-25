<script setup lang="ts">
/** 在项目中核对所选日的合同税率及该业务月的预计回款日。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { errorMessage, request } from './api'

type Action = 'invoice_terms' | 'collection_plan'
type Plan = {
  effective_on:string; editable:Action[]
  invoice_tax_rate?:string|null; expected_collection_on?:string|null
  terms_version?:number; month_version?:number; pending_month_input?:boolean
}
const props = defineProps<{projectId:number}>()
const day = ref(''), data = ref<Plan>(), editing = ref<Action>()
const selected = ref(''), reason = ref(''), error = ref('')
const loading = ref(false), saving = ref(false)
const percent = new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:6})
const rateLabel = computed(()=>data.value?.invoice_tax_rate == null ? '未登记' : percent.format(Number(data.value.invoice_tax_rate)))
const current = computed(()=>data.value?.effective_on === day.value ? data.value : undefined)
let generation = 0
async function read(selectedDay='') {
  const token = ++generation
  loading.value = true
  error.value = ''
  data.value = undefined
  editing.value = undefined
  try {
    const query = selectedDay ? '?'+new URLSearchParams({effective_on:selectedDay}) : ''
    const result = await request<Plan>('/api/pm/projects/'+props.projectId+'/income-plan/'+query)
    if(token === generation) {
      data.value = result
      day.value = result.effective_on
    }
  } catch (err) {
    if(token === generation) error.value = errorMessage(err)
  } finally {
    if(token === generation) loading.value = false
  }
}
function edit(action:Action) {
  if(!current.value?.editable.includes(action)) return
  editing.value = action
  if(action === 'invoice_terms') {
    const rate = Number(current.value.invoice_tax_rate)
    selected.value = rate === 0.06 || rate === 0.01 ? String(rate) : ''
  } else {
    selected.value = current.value.expected_collection_on ?? ''
  }
  reason.value = ''
  error.value = ''
}
async function save() {
  const plan = current.value, action = editing.value
  if(!plan || !action || saving.value || !selected.value || !reason.value.trim()) return
  const token = generation
  saving.value = true
  const change = action === 'invoice_terms'
    ? {invoice_tax_rate:selected.value, plan_version:plan.terms_version}
    : {expected_collection_on:selected.value, plan_version:plan.month_version}
  try {
    await request('/api/pm/projects/'+props.projectId+'/'+action+'/','POST',
      {...change,effective_on:plan.effective_on,change_reason:reason.value.trim()})
    if(token !== generation) return
    message.success(action === 'invoice_terms' ? '已保存合同开票税率' : '已保存预计回款日')
    await read(plan.effective_on)
  } catch(err) {
    if(token === generation) {
      error.value = errorMessage(err)
      data.value = undefined
      editing.value = undefined
    }
  } finally {
    saving.value = false
  }
}
watch(()=>props.projectId,()=>read(),{immediate:true})
onUnmounted(()=>{ ++generation })
</script>
<template>
  <section aria-label="项目收入约定" class="income-plan">
    <form class="date-filter" aria-label="按业务日期查询" @submit.prevent="read(day)">
      <label>业务日期<a-input v-model:value="day" type="date" required :disabled="loading || !!editing" /></label>
      <a-button html-type="submit" :disabled="!day || loading || !!editing">查询</a-button>
    </form>
    <p v-if="loading" role="status">正在读取收入约定…</p>
    <a-alert v-if="error" type="error" :message="error" show-icon role="alert">
      <template #action><a-button size="small" :disabled="saving" @click="read(day)">重新查询</a-button></template>
    </a-alert>
    <template v-if="current">
      <div v-if="'invoice_tax_rate' in current" class="fact">
        <div><h3>合同开票税率</h3><strong>{{rateLabel}}</strong><p>{{current.effective_on}} 适用</p></div>
        <a-button v-if="current.editable.includes('invoice_terms') && !editing" @click="edit('invoice_terms')">登记税率</a-button>
      </div>
      <div v-if="'expected_collection_on' in current" class="fact">
        <div><h3>预计回款日</h3><strong>{{current.expected_collection_on ?? '未登记'}}</strong><p>{{current.effective_on.slice(0,7)}} 业务月</p></div>
        <a-button v-if="current.editable.includes('collection_plan') && !editing" @click="edit('collection_plan')">登记预计日期</a-button>
      </div>
      <p v-if="current.pending_month_input" role="status">本月已有待确认的财务输入，办结后可更新预计日期。</p>
      <form v-if="editing" class="plan-editor" aria-label="登记收入约定" @submit.prevent="save">
        <label v-if="editing==='invoice_terms'">新开票税率
          <select v-model="selected" aria-label="新开票税率" required :disabled="saving">
            <option value="" disabled>选择税率</option>
            <option value="0.06">6%</option><option value="0.01">1%</option>
          </select>
        </label>
        <label v-else>新预计回款日<a-input v-model:value="selected" type="date" required :disabled="saving" /></label>
        <label>登记依据<a-input v-model:value="reason" required :maxlength="4000" :disabled="saving" /></label>
        <div class="buttons"><a-button :disabled="saving" @click="editing=undefined">取消</a-button>
          <a-button type="primary" html-type="submit" :loading="saving" :disabled="!selected || !reason.trim()">保存约定</a-button></div>
      </form>
    </template>
  </section>
</template>
<style scoped>
.income-plan{max-width:580px}.date-filter,.fact,.buttons{display:flex;align-items:flex-end;gap:12px}
.date-filter{margin:8px 0 16px}.income-plan label{display:grid;gap:4px}.fact{align-items:center;justify-content:space-between;padding:16px 0;border-bottom:1px solid var(--line)}
.fact h3,.fact p{font-size:14px;margin:0}.fact strong{display:block;margin:4px 0;font-size:20px;font-variant-numeric:tabular-nums}.fact p{color:var(--muted)}
.plan-editor{display:grid;gap:12px;margin:20px 0}.buttons{justify-content:flex-end}
select{min-height:36px;padding:4px 8px;border:1px solid #a6b2c3;border-radius:8px;background:var(--surface);color:inherit}
</style>
