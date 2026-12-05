<script setup lang="ts">
/** 只读取经授权的同项目、同业务月开票依据，切换条件后忽略旧请求返回的候选。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { allPages, ApiError, errorMessage, request } from './api'
import LedgerField from './LedgerField.vue'

interface Source {
  id:number; settlement_no:string; revision_no?:number; settlement_period_month?:string; suggested_gross_amount:string
  remaining_invoice_amount?:string
}
const props = defineProps<{ projectId?:number; month?:string; modelValue?:number; disabled?:boolean }>()
const emit = defineEmits<{
  select:[id:number | undefined, amount?:string, settlementMonth?:string, remaining?:string]
}>()
const sources = ref<Source[]>([]), busy = ref(false), failure = ref('')
let generation = 0
const choices = computed(() => sources.value.map(row => ({
  value:row.id, label:row.settlement_no + (row.revision_no ? ' · 第 ' + row.revision_no + ' 版' : ''),
})))
const selected = computed(() => sources.value.find(row => row.id === props.modelValue))
function select(id?:number) {
  const row = sources.value.find(item => item.id === id)
  emit('select', row?.id, row?.suggested_gross_amount, row?.settlement_period_month, row?.remaining_invoice_amount)
}
async function load() {
  const token = ++generation
  sources.value = []; failure.value = ''; busy.value = false
  if (!props.projectId || !props.month) return
  busy.value = true
  try {
    const path = '/api/finance/invoices/settlement-options/'
    const first = await request<Page<Source>>(path + '?' + new URLSearchParams({
      project_id:String(props.projectId), period_month:props.month, page_size:'100',
    }))
    const items = await allPages(path, first)
    if (token !== generation) return
    sources.value = items
    // 从结算行进入时也向候选接口复核，不能从路由参数取得金额或接受失效版本。
    if (selected.value) select(selected.value.id)
  } catch (error) {
    if (token === generation) failure.value = error instanceof ApiError && error.status === 403
      ? '当前无权读取该项目的结算依据。' : errorMessage(error)
  } finally { if (token === generation) busy.value = false }
}
watch(() => [props.projectId, props.month], (_, previous) => {
  if (previous) emit('select', undefined)
  void load()
}, {immediate:true})
onUnmounted(() => { ++generation })
</script>
<template>
  <div class="invoice-settlement">
    <LedgerField :model-value="modelValue" field="settlement_feedback_id" input-id="business-settlement_feedback_id"
      label="关联结算单（选填）" :choices="choices" :disabled="disabled || !projectId || !month || busy || !!failure"
      @update:model-value="select" />
    <p v-if="!projectId || !month" class="hint">先选择项目并填写业务归属月。</p>
    <p v-else-if="busy" role="status">正在读取已确认的结算单…</p>
    <p v-else-if="failure" role="alert">{{ failure }} <a-button size="small" @click="load">重试</a-button></p>
    <div v-else-if="selected" class="amount" role="status">
      <span>建议开票金额（元）</span> <strong>{{ selected.suggested_gross_amount }}</strong>
      <p v-if="selected.remaining_invoice_amount !== undefined">该结算剩余应开 <strong>{{selected.remaining_invoice_amount}}</strong> 元，本次票面按剩余金额预填。</p>
      <p v-else>取结算原单实际结款全额。分次开票请核对本次票面金额。</p>
    </div>
    <p v-else-if="modelValue" role="alert">所选结算版本已无法采用，请重新选择。</p>
    <p v-else-if="!sources.length" class="hint">该项目当月没有可用的已确认结算金额。</p>
    <a-button v-if="modelValue && !selected && !busy" type="link" @click="select()">清除关联，改为手工开票</a-button>
  </div>
</template>
<style scoped>
.invoice-settlement {grid-column:1/-1;min-inline-size:0}
.invoice-settlement :deep(.ant-form-item) {margin-bottom:4px}
.invoice-settlement p {margin:4px 0;overflow-wrap:anywhere}
.hint,.amount p {color:var(--muted)}
.amount {padding:8px 12px;background:var(--surface);border-inline-start:3px solid var(--primary)}
.amount strong {font-variant-numeric:tabular-nums}
</style>
