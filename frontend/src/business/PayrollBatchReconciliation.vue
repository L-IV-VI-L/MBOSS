<script setup lang="ts">
/** 按所选工资批次版本核对冻结金额、待办状态与前版差异。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface Total { amount: string | null; count: number; complete: boolean }
interface CurrencyTotal {
  currency_code: string; record_count: number; gross: Total; tax: Total; net: Total; paid: Total
}
interface CurrencyDifference {
  currency_code: string; record_count_delta: number; previous_gross: Total; previous_net: Total
  gross_delta: string | null; net_delta: string | null
}
interface Reconciliation {
  batch_id: number; batch_code: string; batch_revision: number; batch_kind_code: string; period_month: string
  business_period_start: string; business_period_end: string; status_code: string; current: boolean; closed_at: string | null
  record_count: number; void_record_count: number; pending_gross_count: number; pending_tax_count: number
  pending_net_count: number; confirmed_net_count: number
  payment_counts: { none: number; received: number; submitted: number; failed: number; paid: number }
  currency_totals: CurrencyTotal[]
  prior: { batch_id: number; batch_revision: number; status_code: string; record_count: number; record_count_delta: number
    currency_differences: CurrencyDifference[] } | null
}

const props = defineProps<{ batchId: number; batchLabel: string }>()
const visible = ref(false)
const loading = ref(false)
const result = ref<Reconciliation>()
const failure = ref('')
let generation = 0

const stages = [
  { code: 'gross', label: '已确认应发' }, { code: 'tax', label: '已核对税额' },
  { code: 'net', label: '已确认实发' }, { code: 'paid', label: '已付款回执' },
] as const
const paymentLabels = [
  { code: 'none', label: '暂无回执' }, { code: 'received', label: '已接收' },
  { code: 'submitted', label: '已提交' }, { code: 'failed', label: '付款失败' }, { code: 'paid', label: '已付款' },
] as const
const batchKinds: Record<string, string> = { REGULAR: '常规批次', SUPPLEMENT: '补差批次', ADHOC: '独立核算批次' }
const counts = computed(() => result.value ? [
  { label: '工资记录', count: result.value.record_count },
  { label: '待确认应发', count: result.value.pending_gross_count },
  { label: '待有效税额', count: result.value.pending_tax_count },
  { label: '税额已核对，待确认实发', count: result.value.pending_net_count },
  { label: '已确认实发', count: result.value.confirmed_net_count },
] : [])

async function load() {
  const batchId = props.batchId
  const token = ++generation
  result.value = undefined
  failure.value = ''
  loading.value = true
  try {
    const response = await request<Reconciliation>(`/api/preview/payroll/batches/${batchId}/reconciliation/`)
    if (token === generation && visible.value && response.batch_id === batchId) result.value = response
  } catch (error) {
    if (token === generation && visible.value) failure.value = errorMessage(error)
  } finally {
    if (token === generation) loading.value = false
  }
}

watch([visible, () => props.batchId], ([open]) => {
  if (open) void load()
  else { generation += 1; result.value = undefined; failure.value = ''; loading.value = false }
})

function signed(value: string | number) {
  return value !== '0.00' && value !== 0 && !String(value).startsWith('-') ? `+${value}` : String(value)
}
</script>

<template>
  <a-button @click="visible = true">批次复核</a-button>
  <a-modal :open="visible" title="工资批次复核" :width="760" wrap-class-name="business-dialog"
    :mask-closable="false" @cancel="visible = false">
    <p class="reconciliation-batch"><strong>{{ batchLabel }}</strong></p>
    <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure" />
    <a-spin v-if="loading" aria-label="读取批次复核" />
    <template v-if="result">
      <div class="business-actions">
        <a-tag :color="result.current ? 'blue' : undefined">{{ result.current ? '当前批次版本' : '历史批次版本' }}</a-tag>
        <a-tag v-if="result.closed_at" color="success">已封账</a-tag>
        <a-tag v-if="result.status_code === 'VOID'">已作废</a-tag>
        <span>{{ result.period_month.slice(0, 7) }} 工资 · {{ batchKinds[result.batch_kind_code] ?? result.batch_kind_code }}</span>
      </div>
      <dl class="reconciliation-counts" aria-label="核算进度">
        <div v-for="item in counts" :key="item.label"><dt>{{ item.label }}</dt><dd>{{ item.count }} 条</dd></div>
        <div v-if="result.void_record_count"><dt>已作废记录</dt><dd>{{ result.void_record_count }} 条</dd></div>
      </dl>
      <template v-if="result.record_count">
        <h3>付款回执</h3>
        <dl class="reconciliation-counts" aria-label="付款回执统计">
          <div v-for="item in paymentLabels" :key="item.code"><dt>{{ item.label }}</dt><dd>{{ result.payment_counts[item.code] }} 条</dd></div>
        </dl>
      </template>
      <p v-else class="muted">当前版本暂无可复核的工资记录。</p>
      <div v-for="total in result.currency_totals" :key="total.currency_code" class="reconciliation-table">
        <table>
          <caption>确认金额 · {{ total.currency_code }}</caption>
          <thead><tr><th scope="col">核对项</th><th scope="col">合计金额</th><th scope="col">采用记录</th></tr></thead>
          <tbody>
            <tr v-for="stage in stages" :key="stage.code">
              <th scope="row">{{ stage.label }}</th>
              <td class="reconciliation-money">{{ total[stage.code].amount ?? '—' }}</td>
              <td>{{ total[stage.code].count }} / {{ total.record_count }} 条<span v-if="!total[stage.code].complete"> · 未齐</span></td>
            </tr>
          </tbody>
        </table>
      </div>
      <section v-if="result.prior" class="reconciliation-prior" aria-label="与前版对照">
        <h3>与前版对照</h3>
        <p class="muted">V{{ result.prior.batch_revision }} 有 {{ result.prior.record_count }} 条工资记录，本版条数变化 {{ signed(result.prior.record_count_delta) }}。</p>
        <div v-if="result.prior.currency_differences.length" class="reconciliation-table">
          <table>
            <caption>本版减前版 · 两版均完整确认后显示差额</caption>
            <thead><tr><th scope="col">币种</th><th scope="col">记录变化</th><th scope="col">应发差额</th><th scope="col">实发差额</th></tr></thead>
            <tbody>
              <tr v-for="difference in result.prior.currency_differences" :key="difference.currency_code">
                <th scope="row">{{ difference.currency_code }}</th>
                <td>{{ signed(difference.record_count_delta) }}</td>
                <td class="reconciliation-money">
                  {{ difference.gross_delta === null ? '待齐' : signed(difference.gross_delta) }}
                  <span class="muted reconciliation-previous">前版 {{ difference.previous_gross.amount ?? '—' }}<template v-if="!difference.previous_gross.complete"> · 未齐</template></span>
                </td>
                <td class="reconciliation-money">
                  {{ difference.net_delta === null ? '待齐' : signed(difference.net_delta) }}
                  <span class="muted reconciliation-previous">前版 {{ difference.previous_net.amount ?? '—' }}<template v-if="!difference.previous_net.complete"> · 未齐</template></span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
    <template #footer>
      <a-button :loading="loading" @click="load">重新读取</a-button>
      <a-button type="primary" @click="visible = false">关闭</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.reconciliation-batch { overflow-wrap: anywhere; }
.reconciliation-counts { display: grid; grid-template-columns: repeat(auto-fit, minmax(108px, 1fr)); gap: 12px; margin: 16px 0; }
.reconciliation-counts dt { color: var(--muted); }
.reconciliation-counts dd { margin: 4px 0 0; font-weight: 600; font-variant-numeric: tabular-nums; }
.reconciliation-table { margin: 12px 0; overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; }
.reconciliation-table table { width: 100%; border-collapse: collapse; }
.reconciliation-table caption { color: var(--ink); font-weight: 600; text-align: start; padding: 8px 12px; }
.reconciliation-table :is(th, td) { padding: 8px 12px; border-top: 1px solid var(--line); text-align: start; }
.reconciliation-table .reconciliation-money { text-align: end; font-variant-numeric: tabular-nums; white-space: nowrap; }
.reconciliation-previous { display: block; }
.reconciliation-prior { margin-top: 20px; }
</style>
