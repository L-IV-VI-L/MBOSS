<script setup lang="ts">
/** 按来源归属核对人工与共享费用分摊余额。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface Department { id: number; name: string }
interface BalanceScope<Row> {
  items: Row[]; matched_count: number; returned_count: number; is_capped: boolean
  known_unallocated_subtotal: string | null; needs_review_count: number
}
interface LaborRow {
  id: number; batch_code: string; revision_no: number; rule_version: string; coverage_code: 'COMPANY' | 'DEPARTMENT'
  department_id: number | null; department_name: string | null; status_code: 'CONFIRMED' | 'NEEDS_REVIEW'; source_count: number
  source_cost_total: string | null; allocated_total: string | null; unallocated_total: string | null; rounding_difference: string | null
  review_reason?: string | null
}
interface ExpenseRow {
  expense_input_id: number; source_record_key: string; expense_revision_no: number; assignment_code: 'SHARED' | 'UNASSIGNED'
  category_name: string; department_id: number | null; department_name: string | null; source_amount: string | null
  allocation_id: number | null; allocation_revision_no: number | null; allocated_amount: string | null; unallocated_amount: string | null
  previous_allocation_id: number | null; previous_allocation_revision_no: number | null
  status_code: 'CONFIRMED' | 'NEEDS_REVIEW' | 'PLAN_PENDING' | 'UNASSIGNED'
  review_reason?: string | null
}
interface BalanceReport {
  period_month: string; department_id: number | null; departments: Department[]
  labor: BalanceScope<LaborRow> & { known_rounding_subtotal: string | null }
  expenses: BalanceScope<ExpenseRow> & { pending_count: number; unassigned_count: number }
}

const props = defineProps<{ defaultMonth: string }>()
const month = ref(props.defaultMonth)
const department = ref<number>()
const departments = ref<Department[]>([])
const result = ref<BalanceReport>()
const loading = ref(false)
const failure = ref('')
let generation = 0
const statusLabels = { CONFIRMED: '已确认', NEEDS_REVIEW: '待复核', PLAN_PENDING: '分摊待确认', UNASSIGNED: '待分配' }
const reviewReasons: Record<string, string> = {
  LABOR_COST_REVISED: '原人工成本已有确认更正',
  EXPENSE_SOURCE_REVISED: '原费用来源已有确认更正',
  EXPENSE_SOURCE_ALIAS: '同一原始费用行已有其他确认来源',
}
const laborAmounts = [
  { key: 'source_cost_total', dataIndex: 'source_cost_total', title: '来源成本（元）', width: 140, align: 'right' as const },
  { key: 'allocated_total', dataIndex: 'allocated_total', title: '已分配（元）', width: 128, align: 'right' as const },
  { key: 'unallocated_total', dataIndex: 'unallocated_total', title: '未分配余额（元）', width: 140, align: 'right' as const },
  { key: 'rounding_difference', dataIndex: 'rounding_difference', title: '保留尾差（元）', width: 128, align: 'right' as const },
]
const laborColumns = [
  { key: 'batch', title: '人工分摊批次', width: 220 }, { key: 'department', title: '来源归属', width: 140 },
  { key: 'status', title: '状态', width: 140 }, ...laborAmounts,
]
const expenseColumns = [
  { key: 'source', title: '费用来源', width: 220 }, { key: 'department', title: '来源归属', width: 154 },
  { key: 'status', title: '状态与分摊版本', width: 200 },
  { key: 'source_amount', dataIndex: 'source_amount', title: '来源金额（元）', width: 140, align: 'right' as const },
  { key: 'allocated_amount', dataIndex: 'allocated_amount', title: '已分配（元）', width: 130, align: 'right' as const },
  { key: 'unallocated_amount', dataIndex: 'unallocated_amount', title: '未分配余额（元）', width: 150, align: 'right' as const },
]
const departmentLabel = computed(() => {
  const id = result.value?.department_id
  return id ? departments.value.find(item => item.id === id)?.name ?? `部门 #${id}` : '不限部门'
})

function currency(value: string | null): string {
  return value === null ? '暂无确认金额' : `${value} 元`
}

watch(() => props.defaultMonth, value => { if (!month.value) month.value = value })
watch([month, department], load, { immediate: true })

async function load() {
  const token = ++generation
  result.value = undefined
  failure.value = ''
  loading.value = false
  if (!month.value) return
  const query = new URLSearchParams({ period_month: `${month.value}-01` })
  if (department.value) query.set('department_id', String(department.value))
  loading.value = true
  try {
    const report = await request<BalanceReport>(`/api/preview/project-overview/allocation-balances/?${query}`)
    if (token === generation) {
      result.value = report
      departments.value = report.departments
    }
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally { if (token === generation) loading.value = false }
}
</script>

<template>
  <a-alert v-if="failure" class="business-alert" type="error" show-icon role="alert" :message="failure" />
  <a-form class="business-panel business-row" layout="vertical" @submit="load">
    <a-form-item label="分摊月份" html-for="balance-month">
      <a-input id="balance-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-form-item label="分摊归属部门" html-for="balance-department">
      <a-select id="balance-department" v-model:value="department" aria-label="分摊归属部门" allow-clear
        :options="departments.map(item => ({ value: item.id, label: item.name }))" placeholder="不限部门" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!month" :loading="loading">查询分摊余额</a-button>
  </a-form>
  <p v-if="loading" class="balance-scope muted" role="status">正在读取分摊余额。</p>
  <template v-if="result">
    <p class="balance-scope muted" role="status">业务月 {{ result.period_month.slice(0, 7) }} · 归属部门 {{ departmentLabel }}</p>
    <section class="business-panel business-table" aria-label="人工成本分摊余额">
      <h2 class="balance-heading">人工成本分摊余额</h2>
      <dl class="balance-summary">
        <div><dt>已确认未分配小计</dt><dd>{{ currency(result.labor.known_unallocated_subtotal) }}</dd></div>
        <div><dt>已确认保留尾差小计</dt><dd>{{ currency(result.labor.known_rounding_subtotal) }}</dd></div>
      </dl>
      <p class="muted balance-counts">命中 {{ result.labor.matched_count }} 个批次 · 列出 {{ result.labor.returned_count }} 个 · 待复核 {{ result.labor.needs_review_count }} 个</p>
      <a-alert v-if="result.labor.is_capped" class="business-alert" type="warning" show-icon
        message="人工批次结果已截断，小计仅对应已列出的确认来源。" />
      <p v-if="!result.labor.items.length" class="muted balance-empty">此范围暂无确认人工分摊批次。</p>
      <a-table v-else row-key="id" :columns="laborColumns" :data-source="result.labor.items"
        :pagination="{ pageSize: 12, showSizeChanger: false }" :scroll="{ x: 1036 }">
        <template #bodyCell="{ column, record, text }">
          <template v-if="column.key === 'batch'">
            <strong>{{ record.batch_code }} · V{{ record.revision_no }}</strong>
            <div class="muted">{{ record.rule_version }} · 来源 {{ record.source_count }} 条</div>
          </template>
          <span v-else-if="column.key === 'department'">
            {{ record.coverage_code === 'COMPANY' ? '公司批次' : record.department_name ?? '部门待补齐' }}
          </span>
          <template v-else-if="column.key === 'status'">
            <a-tag :color="record.status_code === 'NEEDS_REVIEW' ? 'warning' : 'success'">{{ statusLabels[record.status_code as LaborRow['status_code']] }}</a-tag>
            <div v-if="record.status_code === 'NEEDS_REVIEW'" class="muted">历史冻结金额</div>
            <div v-if="reviewReasons[record.review_reason]" class="muted">{{ reviewReasons[record.review_reason] }}</div>
          </template>
          <span v-else :class="{ muted: record.status_code === 'NEEDS_REVIEW' }">{{ text ?? '暂无确认金额' }}</span>
        </template>
      </a-table>
    </section>
    <section class="business-panel business-table" aria-label="共享费用分摊余额">
      <h2 class="balance-heading">共享费用分摊余额</h2>
      <dl class="balance-summary">
        <div><dt>已确认未分配小计</dt><dd>{{ currency(result.expenses.known_unallocated_subtotal) }}</dd></div>
      </dl>
      <p class="muted balance-counts">
        命中 {{ result.expenses.matched_count }} 笔 · 列出 {{ result.expenses.returned_count }} 笔 · 待复核 {{ result.expenses.needs_review_count }} 笔
        · 分摊待确认 {{ result.expenses.pending_count }} 笔 · 待分配 {{ result.expenses.unassigned_count }} 笔
      </p>
      <a-alert v-if="result.expenses.is_capped" class="business-alert" type="warning" show-icon
        message="费用来源结果已截断，小计仅对应已列出的确认来源。" />
      <p v-if="!result.expenses.items.length" class="muted balance-empty">此范围暂无共享或待归属费用。</p>
      <a-table v-else row-key="expense_input_id" :columns="expenseColumns" :data-source="result.expenses.items"
        :pagination="{ pageSize: 12, showSizeChanger: false }" :scroll="{ x: 1000 }">
        <template #bodyCell="{ column, record, text }">
          <template v-if="column.key === 'source'">
            <strong>{{ record.source_record_key }}</strong>
            <div class="muted">{{ record.category_name }} · 来源 V{{ record.expense_revision_no }} · #{{ record.expense_input_id }}</div>
          </template>
          <template v-else-if="column.key === 'department'">
            <div>{{ record.department_name ?? '未登记部门' }}</div>
            <div class="muted">{{ record.assignment_code === 'SHARED' ? '共享待分摊' : '待归属' }}</div>
          </template>
          <template v-else-if="column.key === 'status'">
            <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : 'warning'">{{ statusLabels[record.status_code as ExpenseRow['status_code']] }}</a-tag>
            <div v-if="reviewReasons[record.review_reason]" class="muted">{{ reviewReasons[record.review_reason] }}</div>
            <div v-if="record.allocation_id" class="muted">
              {{ record.status_code === 'CONFIRMED' ? '确认分摊' : '分摊方案' }} V{{ record.allocation_revision_no }} · #{{ record.allocation_id }}
            </div>
            <div v-if="record.previous_allocation_id" class="muted">历史分摊 V{{ record.previous_allocation_revision_no }} · #{{ record.previous_allocation_id }}</div>
          </template>
          <span v-else-if="column.key === 'unallocated_amount'">{{ text ?? '暂无确认余额' }}</span>
          <span v-else>{{ text ?? '待确认' }}</span>
        </template>
      </a-table>
    </section>
  </template>
</template>

<style scoped>
.balance-scope { margin: 12px 0 0; overflow-wrap: anywhere; }
.balance-heading { margin: 0 0 12px; font-size: 17px; font-weight: 600; }
.balance-summary { display: flex; flex-wrap: wrap; gap: 8px 24px; margin: 0 0 8px; }
.balance-summary > div { min-width: 0; overflow-wrap: anywhere; }
.balance-summary dt { color: var(--muted); }
.balance-summary dd { margin: 4px 0 0; color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }
.balance-counts, .balance-empty { margin: 8px 0; }
</style>
