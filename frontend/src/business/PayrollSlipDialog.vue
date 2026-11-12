<script setup lang="ts">
/** 核对所选工资结果的冻结金额，并打开可打印的单份文档。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface PayrollSlip {
  payroll_id: number; employee_name: string; employee_no: string; department_name: string | null
  batch_code: string; batch_revision: number; batch_kind_code: string; current: boolean; closed_at: string | null
  period_month: string; business_period_start: string; business_period_end: string; confirmed_at: string
  currency_code: string; gross_amount: string; personal_social_amount: string; tax_amount: string; net_amount: string
  payment_status_code: string | null; lines: { line_no: number; category_code: string; amount: string }[]
}

const props = defineProps<{ payrollId?: number }>()
const emit = defineEmits<{ close: [] }>()
const slip = ref<PayrollSlip>()
const content = ref<HTMLElement>()
const loading = ref(false)
const failure = ref('')
let generation = 0
const kindLabels: Record<string, string> = { REGULAR: '常规批次', SUPPLEMENT: '补差批次', ADHOC: '独立核算批次' }
const lineLabels: Record<string, string> = {
  ATTENDANCE: '出勤工资', PERFORMANCE: '绩效', REWARD: '奖励', PENALTY: '扣罚', BUSINESS: '经营调整', CORRECTION: '补差',
}
const paymentLabels: Record<string, string> = { RECEIVED: '已接收', SUBMITTED: '已提交', FAILED: '付款失败', PAID: '已付款' }
const payment = computed(() => slip.value?.payment_status_code ? paymentLabels[slip.value.payment_status_code] : '暂无回执')
const time = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' })

async function load() {
  const id = props.payrollId
  const token = ++generation
  slip.value = undefined
  failure.value = ''
  loading.value = !!id
  if (!id) return
  try {
    const result = await request<PayrollSlip>(`/api/preview/payroll/${id}/slip/`)
    if (token === generation && result.payroll_id === id) slip.value = result
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally {
    if (token === generation) loading.value = false
  }
}
watch(() => props.payrollId, load, { immediate: true })

const printStyles = `
  :root { font: 14px/1.55 "Segoe UI", "Microsoft YaHei", sans-serif; color: #172030; }
  body { max-width: 800px; padding: 24px; margin: auto; }
  h2 { margin: 0 0 12px; font-size: 22px; }
  h3 { margin: 18px 0 6px; font-size: 16px; }
  .slip-toolbar { display: flex; justify-content: flex-end; margin-bottom: 16px; }
  .slip-toolbar button { font: inherit; cursor: pointer; padding: 6px 16px; }
  .slip-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 20px; }
  dt { color: #48556b; }
  dd { margin: 2px 0 0; font-weight: 600; overflow-wrap: anywhere; }
  table { width: 100%; border-collapse: collapse; }
  th, td { text-align: start; padding: 6px 8px; border-bottom: 1px solid #a7b0bd; }
  .slip-money { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .slip-totals { margin: 16px 0; border-top: 1px solid #a7b0bd; padding-top: 8px; }
  .slip-totals div { display: flex; justify-content: space-between; gap: 16px; padding: 2px 8px; }
  @page { size: A4; margin: 16mm; }
  @media print {
    body { padding: 0; margin: 0; max-width: none; }
    .slip-toolbar { display: none; }
    thead { display: table-header-group; }
    tr, .slip-totals { break-inside: avoid; }
  }
`

function openPrintPreview() {
  if (!content.value || !slip.value) return
  const windowForPrint = window.open('', '_blank')
  if (!windowForPrint) {
    failure.value = '打印预览未能打开，请允许此页面打开新窗口后重试。'
    return
  }
  windowForPrint.opener = null
  const documentForPrint = windowForPrint.document
  documentForPrint.title = '已确认工资核对单'
  documentForPrint.documentElement.lang = 'zh-CN'
  const style = documentForPrint.createElement('style')
  style.textContent = printStyles
  documentForPrint.head.append(style)
  const controls = documentForPrint.createElement('div')
  controls.className = 'slip-toolbar'
  const button = documentForPrint.createElement('button')
  button.type = 'button'
  button.textContent = '打印'
  button.addEventListener('click', () => windowForPrint.print())
  controls.append(button)
  documentForPrint.body.replaceChildren(controls, documentForPrint.importNode(content.value, true))
}
</script>

<template>
  <a-modal :open="!!payrollId" title="工资核对单" :width="720" wrap-class-name="business-dialog" :mask-closable="false" @cancel="emit('close')">
    <a-spin v-if="loading" aria-label="读取工资核对单" />
    <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure" />
    <article v-if="slip" ref="content" class="payroll-slip" aria-label="已确认工资核对单">
      <h2>已确认工资核对单</h2>
      <dl class="slip-grid">
        <div><dt>员工及任用工号</dt><dd>{{ slip.employee_name }} · {{ slip.employee_no }}</dd></div>
        <div><dt>工资归属部门</dt><dd>{{ slip.department_name ?? '—' }}</dd></div>
        <div><dt>工资月及币种</dt><dd>{{ slip.period_month.slice(0, 7) }} · {{ slip.currency_code }}</dd></div>
        <div><dt>核算期间</dt><dd>{{ slip.business_period_start }} 至 {{ slip.business_period_end }} 前</dd></div>
        <div><dt>工资批次版本</dt><dd>{{ slip.batch_code }} · V{{ slip.batch_revision }} · {{ kindLabels[slip.batch_kind_code] ?? slip.batch_kind_code }}</dd></div>
        <div><dt>批次及付款回执</dt><dd>{{ slip.current ? '当前版本' : '历史版本' }} · {{ slip.closed_at ? '已封账' : '待封账' }} · {{ payment ?? '待核对' }}</dd></div>
        <div><dt>实发确认时间（北京时间）</dt><dd>{{ time.format(new Date(slip.confirmed_at)) }}</dd></div>
        <div><dt>工资结果编号</dt><dd>#{{ slip.payroll_id }}</dd></div>
      </dl>
      <h3>应发构成</h3>
      <table aria-label="应发构成">
        <thead><tr><th scope="col">序号</th><th scope="col">明细</th><th scope="col" class="slip-money">金额</th></tr></thead>
        <tbody>
          <tr v-for="line in slip.lines" :key="line.line_no">
            <td>{{ line.line_no }}</td><td>{{ lineLabels[line.category_code] ?? line.category_code }}</td><td class="slip-money">{{ line.amount }}</td>
          </tr>
        </tbody>
      </table>
      <dl class="slip-totals" aria-label="冻结工资金额">
        <div><dt>应发</dt><dd>{{ slip.gross_amount }}</dd></div>
        <div><dt>个人社保</dt><dd>{{ slip.personal_social_amount }}</dd></div>
        <div><dt>个税</dt><dd>{{ slip.tax_amount }}</dd></div>
        <div><dt>实发</dt><dd>{{ slip.net_amount }}</dd></div>
      </dl>
    </article>
    <template #footer>
      <a-button v-if="failure && !slip" :loading="loading" @click="load">重新读取</a-button>
      <a-button @click="emit('close')">关闭</a-button>
      <a-button type="primary" :disabled="!slip" @click="openPrintPreview">打开打印预览</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.payroll-slip h2 { margin: 0 0 12px; font-size: 18px; }
.payroll-slip h3 { margin: 16px 0 8px; }
.slip-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.payroll-slip dt { color: var(--muted); }
.payroll-slip dd { margin: 4px 0 0; font-weight: 600; overflow-wrap: anywhere; }
.payroll-slip table { width: 100%; border-collapse: collapse; }
.payroll-slip :is(th, td) { text-align: start; padding: 8px; border-bottom: 1px solid var(--line); }
.payroll-slip .slip-money { text-align: end; }
.slip-totals { margin: 12px 0 0; }
.slip-totals div { display: flex; align-items: baseline; justify-content: space-between; padding: 4px 8px; }
.slip-money, .slip-totals dd { font-variant-numeric: tabular-nums; }
@media (max-width: 480px) { .slip-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
