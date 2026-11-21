<script lang="ts">
import type { MonthResultSourceReview } from './month-result-source-review'

interface SharedExpenseReference {
  expense_allocation_id: number; component_code: string; expense_key?: string; revision_no?: number; amount?: string
}
interface SourceLine {
  id: number; line_no: number; source_kind_code: string; component_code: string
  source_id: number | null; source_revision_no: number | null; used_amount: string | null
}
export interface FrozenMonthResult extends MonthResultSourceReview {
  id: number; revision_no: number; status_code: string; result_basis_code: string
  recognized_income_amount: string | null; selected_income_amount?: string | null
  business_cost: string | null; labor_cost: string | null; management_cost: string | null
  sales_expense: string | null; total_cost: string | null; profit_amount: string | null
  period_month?: string; project_version_id?: number; income_basis_code?: string
  inputs: { shared_expense_sources?: SharedExpenseReference[] }; shared_expense_evidence?: SharedExpenseReference[]
  sources?: SourceLine[]; sources_total_count?: number
}
</script>

<script setup lang="ts">
/** 月结版本的冻结金额和实际采用的来源，可从月结和经营看板查看。 */
import { computed } from 'vue'
import { sourceReviewMessages, sourceReviewStatus } from './month-result-source-review'

const props = defineProps<{ open: boolean; snapshot?: FrozenMonthResult; projectName?: string; loading?: boolean; error?: string }>()
defineEmits<{ close: []; retry: [] }>()
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const components: Record<string, string> = {
  BASE_FEE: '基础服务费', COMMISSION: '佣金', RECOGNIZED_INCOME: '确认收入', BUSINESS_COST: '主营成本',
  LABOR_COST: '人工成本', MANAGEMENT_COST: '管理费用', SALES_COST: '销售费用',
}
const sourceKinds: Record<string, string> = {
  TERMS: '项目条款', SETTLEMENT: '结算确认', MONTHLY_FINANCE: '月度财务输入', EXPENSE: '项目费用',
  SHARED_EXPENSE: '共享费用分摊', LABOR: '人工分摊',
}
const shared = computed(() => props.snapshot?.shared_expense_evidence?.length ? props.snapshot.shared_expense_evidence
  : props.snapshot?.inputs.shared_expense_sources ?? [])
const amount = (value: string | null | undefined) => value == null ? '—' : `${value} 元`
</script>

<template>
  <a-modal :open="open" title="月度经营结果快照" :footer="null" :width="650" wrap-class-name="business-dialog" @cancel="$emit('close')">
    <p v-if="loading" class="muted" role="status">正在读取月结快照。</p>
    <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error">
      <template #action><a-button size="small" @click="$emit('retry')">重新读取快照</a-button></template>
    </a-alert>
    <template v-if="snapshot">
      <p v-if="projectName || snapshot.period_month" class="snapshot-text">{{ [projectName, snapshot.period_month?.slice(0, 7)].filter(Boolean).join(' · ') }}</p>
      <a-alert v-if="sourceReviewStatus(snapshot)" class="business-alert" type="warning" show-icon :message="sourceReviewStatus(snapshot)">
        <template #description>
          <p>金额与所用依据按保存时的版本显示。</p>
          <ul class="business-list">
            <li v-for="reason in sourceReviewMessages(snapshot)" :key="reason">{{ reason }}</li>
          </ul>
        </template>
      </a-alert>
      <a-descriptions :column="1" size="small">
        <a-descriptions-item label="保存版本">结果 #{{ snapshot.id }} · V{{ snapshot.revision_no }} · {{ statuses[snapshot.status_code] ?? snapshot.status_code }}</a-descriptions-item>
        <a-descriptions-item v-if="snapshot.project_version_id" label="项目归属版本">#{{ snapshot.project_version_id }}</a-descriptions-item>
        <a-descriptions-item label="确认收入">{{ amount(snapshot.recognized_income_amount) }}</a-descriptions-item>
        <a-descriptions-item v-if="snapshot.income_basis_code" label="月结采用收入">{{ amount(snapshot.selected_income_amount) }}</a-descriptions-item>
        <a-descriptions-item label="主营成本">{{ amount(snapshot.business_cost) }}</a-descriptions-item>
        <a-descriptions-item label="人工成本">{{ amount(snapshot.labor_cost) }}</a-descriptions-item>
        <a-descriptions-item label="管理费用">{{ amount(snapshot.management_cost) }}</a-descriptions-item>
        <a-descriptions-item label="总成本">{{ amount(snapshot.total_cost) }}</a-descriptions-item>
        <a-descriptions-item label="利润">{{ amount(snapshot.profit_amount) }}</a-descriptions-item>
      </a-descriptions>
      <section v-if="snapshot.sources?.length" class="snapshot-section" aria-label="月结采用的冻结来源">
        <h2>采用的冻结来源</h2>
        <p v-if="snapshot.sources_total_count && snapshot.sources_total_count > snapshot.sources.length" class="muted">
          已列出 {{ snapshot.sources.length }} 条来源，共 {{ snapshot.sources_total_count }} 条。
        </p>
        <ul class="business-list">
          <li v-for="line in snapshot.sources" :key="line.id">
            <strong>{{ sourceKinds[line.source_kind_code] ?? line.source_kind_code }} · {{ components[line.component_code] ?? line.component_code }}</strong>
            <div class="muted">
              第 {{ line.line_no }} 条<template v-if="line.source_id"> · 来源 #{{ line.source_id }}</template>
              <template v-if="line.source_revision_no"> · V{{ line.source_revision_no }}</template>
              <template v-if="line.used_amount != null"> · {{ amount(line.used_amount) }}</template>
            </div>
          </li>
        </ul>
      </section>
      <section v-if="shared.length" class="snapshot-section" aria-label="月度结果采用的共享费用">
        <h2>采用的共享费用</h2>
        <ul class="business-list">
          <li v-for="line in shared" :key="line.expense_allocation_id">
            <strong>{{ line.expense_key ?? '共享费用分摊' }}<template v-if="line.revision_no"> · V{{ line.revision_no }}</template></strong>
            <div class="muted">分摊 #{{ line.expense_allocation_id }} · {{ components[line.component_code] ?? line.component_code }}<template v-if="line.amount != null"> · {{ amount(line.amount) }}</template></div>
          </li>
        </ul>
      </section>
    </template>
  </a-modal>
</template>

<style scoped>
.snapshot-text, .snapshot-section { overflow-wrap: anywhere; }
.snapshot-section { margin-top: 12px; }
.snapshot-section h2 { margin: 0; font-size: 15px; font-weight: 600; }
</style>
