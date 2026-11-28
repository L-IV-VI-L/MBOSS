<script setup lang="ts">
/** 两个报销入口共用同一金额反馈，数据来自正在填写的明细。 */
import { formatCents, uppercaseMoney, type ReimbursementSummary } from './reimbursementAmounts'

defineProps<{summary:ReimbursementSummary}>()
</script>
<template>
  <section class="reimbursement-total" role="status" aria-label="报销金额核对" aria-atomic="true">
    <div class="amount"><span>本次报销合计</span>
      <template v-if="summary.amount !== null"><strong>{{ formatCents(summary.amount) }}</strong><span>元</span></template>
      <span v-else>待核对</span>
    </div>
    <p v-if="summary.issue">{{ summary.issue }}</p>
    <p v-else>报销金额大写　{{ uppercaseMoney(summary.amount) }}</p>
  </section>
</template>
<style scoped>
.reimbursement-total { min-width:0; margin-top:12px; overflow-wrap:anywhere }
.amount { display:flex; flex-wrap:wrap; align-items:baseline; gap:4px 8px }
.amount strong { color:var(--ink); font-size:20px; font-variant-numeric:tabular-nums }
p { margin:4px 0 0; color:var(--muted) }
</style>
