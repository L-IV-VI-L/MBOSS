<script setup lang="ts">
/** 按工资所属月核对人员与实际发薪回执。 */
import { ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

const props = defineProps<{ month: string }>()
interface EmployeePayment {
  employee_id: number
  name: string
  is_paid: boolean
  paid_on: string | null
  pending_calculation: boolean
  payment_status_code: string | null
}
interface PaymentMonth {
  owed_count: number
  paid_count: number
  items: EmployeePayment[]
  page: number
  page_size: number
}
const result = ref<PaymentMonth>()
const open = ref(false)
const loading = ref(false)
const error = ref('')
let sequence = 0
const columns = [
  { title: '员工', dataIndex: 'name' },
  { title: '发薪状态', key: 'status', width: 140 },
  { title: '实际付款日期', key: 'paid_on', width: 160 },
]

async function load(page = 1) {
  if (!props.month || !open.value) return
  const token = ++sequence
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ period_month: `${props.month}-01`, page: String(page) })
    const data = await request<PaymentMonth>(`/api/preview/payroll/month-payment/?${query}`)
    if (token === sequence) result.value = data
  } catch (failure) {
    if (token === sequence) {
      result.value = undefined
      error.value = errorMessage(failure)
    }
  } finally {
    if (token === sequence) loading.value = false
  }
}

watch(() => [props.month, open.value], () => {
  ++sequence
  result.value = undefined
  error.value = ''
  loading.value = false
  void load()
})

function status(row: EmployeePayment) {
  if (row.is_paid) return '已发'
  if (row.pending_calculation) return '待核算'
  if (row.payment_status_code === 'FAILED') return '付款失败'
  if (row.payment_status_code === 'PARTIALLY_PAID') return '部分已发'
  if (row.payment_status_code === 'SUBMITTED') return '付款已提交'
  return '待付款确认'
}
</script>

<template>
  <a-button :disabled="!month" :aria-expanded="open" aria-controls="payroll-month-payment" @click="open = !open">
    {{ open ? '收起应发人数与发薪状态' : '查看应发人数与发薪状态' }}
  </a-button>
  <section v-if="open" id="payroll-month-payment" class="business-panel business-table" aria-label="月度发薪状态">
    <div class="business-actions">
      <strong>{{ month }} 工资</strong>
      <span v-if="result" role="status">应发 {{ result.owed_count }} 人 · 已发 {{ result.paid_count }} 人</span>
      <a-button size="small" :loading="loading" @click="load(result?.page ?? 1)">刷新</a-button>
    </div>
    <a-alert v-if="error" class="business-alert" :message="error" type="error" show-icon />
    <a-table v-else size="small" row-key="employee_id" :columns="columns" :data-source="result?.items ?? []" :loading="loading"
      :locale="{ emptyText: '本月暂无应发人员' }" :scroll="{ x: 480 }"
      :pagination="result ? { current: result.page, total: result.owed_count, pageSize: result.page_size, showSizeChanger: false, onChange: load } : false">
      <template #bodyCell="{ column, record }">
        <a-tag v-if="column.key === 'status'" :color="record.is_paid ? 'success' : undefined">{{ status(record) }}</a-tag>
        <span v-else-if="column.key === 'paid_on'">{{ record.paid_on ?? '—' }}</span>
      </template>
    </a-table>
  </section>
</template>
