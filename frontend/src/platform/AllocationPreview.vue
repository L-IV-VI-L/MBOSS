<script setup lang="ts">
/** 预览按经办人选定的核销生效日计算，只展示服务端返回的获授权金额。 */
import { computed, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from './api'

interface Preview { receipt_available:string; amount:string; max_allocatable:string; remaining_balance:string | null }
const props = defineProps<{ receivableId:number; receiptId?:number; effectiveOn?:string; amount?:string }>()
const result = ref<Preview>()
const busy = ref(false), restricted = ref(false), failure = ref(''), revision = ref(0)
const canSubmit = computed(() => result.value?.remaining_balance != null || restricted.value)
function refresh() { revision.value++ }
defineExpose({ canSubmit, refresh })

// 每次编辑立即撤下旧金额。只有当前凭据、日期和金额的响应可以重新开放提交。
watch(() => [props.receivableId, props.receiptId, props.effectiveOn, props.amount, revision.value], (_, __, onCleanup) => {
  result.value = undefined
  restricted.value = false
  failure.value = ''
  busy.value = false
  const { receivableId, receiptId, effectiveOn } = props
  const amount = props.amount?.trim()
  if (!receiptId || !effectiveOn || !amount) return
  let current = true
  busy.value = true
  const timer = window.setTimeout(async () => {
    try {
      const preview = await request<Preview>(`/api/finance/receivables/${receivableId}/allocation-preview/`, 'POST', {
        receipt_id:receiptId, effective_on:effectiveOn, amount,
      })
      if (current) result.value = preview
    } catch (error) {
      if (!current) return
      // 核销写入与余额读取各有授权；没有预览读权的经办人沿用原核销动作。
      if (error instanceof ApiError && error.status === 403) restricted.value = true
      else failure.value = error instanceof ApiError && error.status === 400
        ? '无法按本次输入核销，请核对到账凭据、生效日和可用金额。' : errorMessage(error)
    } finally {
      if (current) busy.value = false
    }
  }, 200)
  onCleanup(() => { current = false; window.clearTimeout(timer) })
}, { immediate:true })
</script>
<template>
  <section class="allocation-preview" aria-label="核销预览">
    <h3>核销预览</h3>
    <div aria-live="polite" aria-atomic="true">
      <template v-if="result">
        <p>核销生效日 {{ effectiveOn }} · 金额单位为元</p>
        <dl>
          <dt>到账凭据可用额</dt><dd>{{ result.receipt_available }}</dd>
          <dt>本次核销额</dt><dd>{{ result.amount }}</dd>
          <template v-if="result.remaining_balance !== null">
            <dt>预计剩余应收</dt><dd><strong>{{ result.remaining_balance }}</strong></dd>
          </template>
          <template v-else>
            <dt>本次可核销上限</dt><dd><strong>{{ result.max_allocatable }}</strong></dd>
          </template>
        </dl>
        <p v-if="result.remaining_balance === null" role="alert">本次金额超过可核销上限，请调低金额或核对到账凭据。</p>
      </template>
      <p v-else-if="busy">正在核对核销余额…</p>
      <p v-else-if="restricted">当前凭据无法预览，提交时将重新校验关联关系和权限。</p>
      <p v-else-if="failure" role="alert">{{ failure }} <a-button type="link" size="small" @click="refresh">重新预览</a-button></p>
      <p v-else>选择到账凭据并填写生效日期、金额，即可查看预计余额。</p>
    </div>
  </section>
</template>
<style scoped>
.allocation-preview {border-top:1px solid var(--line);padding-top:12px;overflow-wrap:anywhere}
h3 {font-size:1rem;margin:0 0 4px}
p {color:var(--muted);margin:0}
dl {display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 16px;margin:8px 0 0}
dt {color:var(--muted)}
dd {margin:0;text-align:right;font-variant-numeric:tabular-nums}
</style>
