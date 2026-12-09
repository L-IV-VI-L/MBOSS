<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 主播月人工先核对各项目的实播时长和金额，零实播由经办人选择去向。 */
import { computed, ref } from 'vue'
import { allPages, ApiError, errorMessage, request } from './api'
import { cents, money } from '../shared/money'

interface Cost { id: number; employee_name?: string; period_month?: string; status_code?: string; cost_amount?: string }
interface ProjectLine { id: number; name: string; seconds: string; amount: string | null }
type Decision = 'ALLOCATE' | 'DEFER'
interface Review {
  basis: string; mode: 'MANUAL' | 'LIVE'; period_month: string; cost_amount: string; projects: ProjectLine[]
  total_seconds: string; remainder: string; prior_batch_id: number | null; prior_revision: number | null; prior_decision: Decision | null; prior_reason?: string
}
const emit = defineEmits<{ saved: []; legacy: [] }>()
const open = ref(false), busy = ref(false), error = ref(''), success = ref('')
const costs = ref<Cost[]>([]), costId = ref<number>(), review = ref<Review>(), allowLegacy = ref(false)
const decision = ref<Decision>(), reason = ref(''), remainderProject = ref<number>()
const chosen = computed(() => costs.value.find(cost => cost.id === costId.value))
const manual = computed(() => review.value?.mode === 'MANUAL')
const needsReason = computed(() => manual.value || !!review.value?.prior_batch_id)
const tail = computed(() => cents(review.value?.remainder ?? '0') ?? 0n)
const ready = computed(() => !!review.value && (!manual.value || !!decision.value) &&
  (!needsReason.value || !!reason.value.trim()) && (tail.value === 0n || !!remainderProject.value))

function duration(value: string) {
  // 接口保留参与段的小数秒；小时仅作阅读，分摊始终用服务端原始时长。
  const hundredths = Math.round(Number(formatDecimal(value)) * 100)
  if (!hundredths) return '0 小时'
  const hours = Math.floor(hundredths / 360000), minutes = Math.floor(hundredths % 360000 / 6000)
  const rest = hundredths % 6000 / 100
  return [hours && hours+' 小时', minutes && minutes+' 分', rest && formatDecimal(rest)+' 秒'].filter(Boolean).join(' ')
}
function lineAmount(line: ProjectLine) {
  if (manual.value) return decision.value === 'ALLOCATE' ? review.value?.cost_amount : decision.value === 'DEFER' ? '0.00' : undefined
  const amount = cents(line.amount ?? '')
  return amount === undefined ? undefined : money(amount + (remainderProject.value === line.id ? tail.value : 0n))
}
function canTakeTail(line: ProjectLine) {
  const amount = cents(line.amount ?? '')
  return amount !== undefined && amount + tail.value >= 0n
}
async function start() {
  open.value = true; busy.value = true; success.value = ''; error.value = ''
  costs.value = []; costId.value = undefined; review.value = undefined; allowLegacy.value = false
  try {
    const rows = await allPages<Cost>('/api/hr/employee-costs/')
    costs.value = rows.filter(row => row.status_code === 'CONFIRMED' && row.period_month &&
      typeof row.cost_amount === 'string' && cents(row.cost_amount) !== undefined)
    allowLegacy.value = rows.some(row => row.status_code !== 'DRAFT' && !costs.value.includes(row))
  } catch (e) { error.value = errorMessage(e) }
  finally { busy.value = false }
}
async function preview() {
  busy.value = true; error.value = ''; decision.value = undefined; reason.value = ''; remainderProject.value = undefined
  try {
    review.value = await request<Review>('/api/pm/labor-shares/live-review/', 'POST', {cost_id:costId.value})
  } catch (e) {
    error.value = e instanceof ApiError && e.status === 400 ? '请核对成本版本、主播任期和实播记录。跨项目实播时段重叠时须先更正。' : errorMessage(e)
    if (e instanceof ApiError && e.status === 403) allowLegacy.value = true
  } finally { busy.value = false }
}
async function confirmShare() {
  const plan = review.value
  if (!plan || !ready.value || busy.value) return
  busy.value = true; error.value = ''
  try {
    await request('/api/pm/labor-shares/live-confirm/', 'POST', {cost_id:costId.value, basis:plan.basis,
      prior_batch_id:plan.prior_batch_id, ...(manual.value ? {decision:decision.value} : {}),
      ...(needsReason.value ? {change_reason:reason.value.trim()} : {}),
      ...(remainderProject.value ? {remainder_project_id:remainderProject.value} : {})})
    success.value = decision.value === 'DEFER' ? '已登记待分摊，可按人员和月份重新办理。' : '主播人工分摊已确认'
    open.value = false; emit('saved')
  } catch (e) {
    error.value = e instanceof ApiError && e.status === 400 ? '分摊未保存。请重新核对成本、项目范围和当前版本。' : errorMessage(e)
  } finally { busy.value = false }
}
</script>
<template>
  <a-button type="primary" @click="start">按实播确认分摊</a-button>
  <span v-if="success" role="status">{{success}}</span>
  <a-modal v-model:open="open" title="核对主播人工分摊" :footer="null" :mask-closable="false" :closable="!busy" :keyboard="!busy">
    <form v-if="!review" class="host-form" @submit.prevent="preview">
      <label>已确认人员成本<select v-model="costId" required :disabled="busy">
        <option disabled :value="undefined">请选择人员和月份</option>
        <option v-for="c in costs" :key="c.id" :value="c.id">{{c.employee_name && c.employee_name !== '***' ? c.employee_name : '成本单'}} · {{c.period_month?.slice(0,7)}} · {{formatDecimal(c.cost_amount)}} 元 · #{{c.id}}</option>
      </select></label>
      <p v-if="!busy && !costs.length && !error">当前没有可核对金额的已确认成本单。</p>
      <div class="actions"><a-button v-if="allowLegacy" :disabled="busy" @click="open=false; emit('legacy')">凭成本单号办理</a-button>
        <a-button type="primary" html-type="submit" :loading="busy" :disabled="!costId">核对分摊</a-button></div>
    </form>
    <form v-else class="host-form" @submit.prevent="confirmShare">
      <p><strong>{{chosen?.employee_name && chosen.employee_name !== '***' ? chosen.employee_name : '成本单 #'+costId}}</strong> · {{review.period_month}}</p>
      <div class="summary"><span>人员成本 <strong>{{formatDecimal(review.cost_amount)}} 元</strong></span><span>已确认实播 {{duration(review.total_seconds)}}</span></div>
      <p v-if="review.prior_revision">当前为第 {{review.prior_revision}} 版{{review.prior_decision==='DEFER' ? '（待分摊）' : review.prior_decision==='ALLOCATE' ? '（全额计入项目）' : ''}}，本次确认将生成更正版本。</p>
      <p v-if="review.prior_reason">上次核对原因：{{review.prior_reason}}</p>
      <template v-if="manual">
        <p>主播整月仅关联「{{review.projects[0]?.name}}」，本月没有已确认的实播时长。</p>
        <fieldset :disabled="busy"><legend>核对后的处理决定</legend>
          <label class="radio"><input v-model="decision" type="radio" value="ALLOCATE">全额计入该项目</label>
          <label class="radio"><input v-model="decision" type="radio" value="DEFER">保留待分摊</label>
        </fieldset>
      </template>
      <table><caption>项目承担明细</caption><thead><tr><th>项目</th><th>实播时长</th><th>承担金额（元）</th></tr></thead>
        <tbody><tr v-for="p in review.projects" :key="p.id"><th scope="row">{{p.name}}</th><td>{{duration(p.seconds)}}</td><td>{{formatDecimal(lineAmount(p), { empty: '待决定' })}}</td></tr></tbody>
      </table>
      <p v-if="decision==='DEFER'">待分摊金额 {{formatDecimal(review.cost_amount)}} 元</p>
      <label v-if="tail !== 0n">舍入尾差 {{formatDecimal(review.remainder)}} 元，由哪个项目承担<select v-model="remainderProject" required :disabled="busy">
        <option disabled :value="undefined">请选择项目</option>
        <option v-for="p in review.projects" :key="p.id" :value="p.id" :disabled="!canTakeTail(p)">{{p.name}}</option>
      </select></label>
      <label v-if="needsReason">{{manual ? '核对原因' : '更正原因'}}<textarea v-model="reason" required maxlength="1000" rows="2" :disabled="busy"></textarea></label>
      <div class="actions"><a-button :disabled="busy" @click="review=undefined; error=''">重新核对</a-button>
        <a-button type="primary" html-type="submit" :disabled="!ready" :loading="busy">{{decision==='DEFER' ? '确认待分摊' : '确认分摊'}}</a-button></div>
    </form>
    <a-alert v-if="error" role="alert" type="error" :message="error" show-icon />
  </a-modal>
</template>
<style scoped>
.host-form,.host-form label{display:grid;gap:6px;min-width:0}.host-form{gap:14px}.host-form p{margin:0}
.host-form select,.host-form textarea{width:100%;min-height:36px;border:1px solid var(--line);border-radius:6px;padding:5px 8px;color:inherit;background:var(--surface)}
.summary,.actions,.host-form .radio{display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px}.summary{background:var(--canvas);padding:10px 12px;border-radius:6px}
.host-form table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}.host-form caption{text-align:left;caption-side:top}
.host-form th,.host-form td{padding:8px 4px;border-bottom:1px solid var(--line);text-align:right;overflow-wrap:anywhere}.host-form th:first-child{text-align:left}
.actions{justify-content:flex-end}.host-form fieldset{border:0;padding:0}.host-form legend{font-weight:600}.host-form .radio{min-height:36px;gap:8px}
@media(max-width:480px){.host-form select,.host-form .radio,.actions button{min-height:44px}}
</style>
