<script setup lang="ts">
/** 财务按终审原行选择本次实际付款，部分付款仍由经办人填写银行实际金额。 */
import { computed, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from './api'

type Line = {
  approved_line_no:number; description:string; subcategory:string; approved_amount:string
  paid_amount?:string; remaining_amount?:string
}
const props = defineProps<{recordId:number; amount?:string; disabled?:boolean}>()
const chosen = defineModel<number|string>()
const emit = defineEmits<{version:[version:string]; changeLine:[]; ready:[ready:boolean]}>()
const lines = ref<Line[]>([]), busy = ref(false), manual = ref(false), failure = ref('')
const retry = ref(0)
const selected = computed(() => lines.value.find(line => line.approved_line_no === chosen.value))
const settled = computed(() => lines.value.length > 0 && lines.value.every(line => line.remaining_amount === '0.00'))
const options = computed(() => lines.value.map(line => ({
  value:line.approved_line_no, disabled:line.remaining_amount === '0.00',
  label:[`第 ${line.approved_line_no} 行`, line.subcategory, line.description,
    line.remaining_amount === '0.00' ? '已付清' : line.remaining_amount ? `待付 ${line.remaining_amount} 元` : ''].filter(Boolean).join(' · '),
})))
function cents(value?:string) {
  const match = /^\+?(\d+)(?:\.(\d{1,2}))?$/.exec(String(value ?? '').trim())
  return match ? BigInt(match[1]) * 100n + BigInt((match[2] ?? '').padEnd(2,'0')) : undefined
}
const overLimit = computed(() => {
  const remaining = cents(selected.value?.remaining_amount), amount = cents(props.amount)
  return amount !== undefined && remaining !== undefined && amount > remaining
})
const canSubmit = computed(() => !busy.value && !failure.value && !overLimit.value &&
  (manual.value ? !!String(chosen.value ?? '').trim() : !!selected.value && selected.value.remaining_amount !== '0.00'))
watch(canSubmit, value => emit('ready', value), {immediate:true, flush:'sync'})

watch([() => props.recordId, retry], async ([id], _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  chosen.value = undefined
  lines.value = []; failure.value = ''; manual.value = false; busy.value = true
  try {
    const result = await request<{action_version:string; results:Line[]}>(`/api/finance/reimbursements/${id}/payable-lines/`)
    if (current) { lines.value = result.results; emit('version', result.action_version) }
  } catch (reason) {
    if (!current) return
    // 单独获准填写行号的经办人保留原办理方式，后端仍会检查本单和余额。
    if (reason instanceof ApiError && reason.status === 403) manual.value = true
    else failure.value = errorMessage(reason)
  } finally { if (current) busy.value = false }
}, {immediate:true})

function select(value:number) {
  if (value !== chosen.value) emit('changeLine')
  chosen.value = value
}
</script>
<template>
  <div class="payable-line">
    <a-form-item v-if="manual" label="终审原单行号" html-for="business-approved_line_no" required>
      <a-input id="business-approved_line_no" v-model:value="chosen" inputmode="numeric" :disabled="disabled" />
      <p>当前权限无法浏览终审明细，请按批准的原单填写行号。</p>
    </a-form-item>
    <a-form-item v-else label="终审报销明细" html-for="business-approved_line_no" required>
      <a-select id="business-approved_line_no" :value="chosen" :options="options" show-search option-filter-prop="label"
        placeholder="选择本次付款的费用行" :loading="busy" :disabled="disabled || busy || !!failure || settled" @change="select" />
    </a-form-item>
    <p v-if="failure" role="alert">{{ failure }} <a-button type="link" @click="retry++">重新读取</a-button></p>
    <p v-else-if="settled" role="status">本单所有终审明细均已付清。</p>
    <div v-else-if="selected" aria-live="polite">
      <dl>
        <div><dt>批准金额</dt><dd>{{ selected.approved_amount }} 元</dd></div>
        <template v-if="selected.remaining_amount !== undefined">
          <div><dt>累计已付</dt><dd>{{ selected.paid_amount }} 元</dd></div>
          <div><dt>剩余待付</dt><dd><strong>{{ selected.remaining_amount }} 元</strong></dd></div>
        </template>
      </dl>
      <p v-if="selected.remaining_amount === undefined">当前权限无法查看该行的累计付款。</p>
      <p v-if="overLimit" role="alert">本次付款超过该行剩余待付金额。</p>
    </div>
  </div>
</template>
<style scoped>
.payable-line {grid-column:1/-1;min-width:0}
.ant-form-item {margin-bottom:8px}
dl {display:flex;flex-wrap:wrap;gap:8px 24px;margin:0 0 8px}
dt,p {color:var(--muted)}
dd,p {margin:0}
dd {font-variant-numeric:tabular-nums}
</style>
