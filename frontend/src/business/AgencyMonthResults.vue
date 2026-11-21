<script setup lang="ts">
/** 仅汇总明确选中的代运营品牌，公共金额单独展示。 */
import { computed, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import AllocationBalancesPanel from './AllocationBalancesPanel.vue'

const props = defineProps<{ defaultMonth: string; projects: { value: number; label: string }[]; projectsLoading: boolean }>()
type Metric = 'income' | 'total_cost' | 'profit'
interface MetricTotal {
  total: string | null
  confirmed_subtotal: string | null
  missing_count: number
  stale_count: number
  zero_count: number
}
interface AgencyResult {
  items: (Record<Metric, string | null> & { id: number; project_name: string; project_code: string; source_review_fields?: string[] })[]
  unassigned: {
    labor_unallocated_amount: string | null
    shared_expense_unallocated_amount: string | null
    expense_without_project_amount: string | null
  }
  summary: {
    page: number; page_size: number; matched_count: number; profit_margin_percent: string | null
    metrics: Record<Metric, MetricTotal>
  }
}
const metrics: { key: Metric; label: string; field: string }[] = [
  { key: 'income', label: '确认收入', field: 'selected_income_amount' },
  { key: 'total_cost', label: '总成本', field: 'total_cost' },
  { key: 'profit', label: '经营利润', field: 'profit_amount' },
]
const columns = [
  { title: '品牌项目', dataIndex: 'project_name', key: 'project' },
  ...metrics.map(item => ({ title: item.label + '（元）', key: item.key, dataIndex: item.key, align: 'right' as const })),
]
const month = ref(props.defaultMonth)
const projectIds = ref<number[]>([])
const selection = computed(() => `${month.value}|${[...projectIds.value].sort((a, b) => a - b).join(',')}`)
const applied = ref('')
const result = ref<AgencyResult>()
const active = computed(() => selection.value === applied.value ? result.value : undefined)
const showUnassigned = ref(false)
const loading = ref(false)
const error = ref('')
let sequence = 0

async function load(page = 1) {
  if (!month.value || !projectIds.value.length) return
  const token = ++sequence
  const selected = selection.value
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ period_month: `${month.value}-01`, project_ids: projectIds.value.join(','), page: String(page) })
    const data = await request<AgencyResult>(`/api/preview/project-overview/agency/?${query}`)
    if (token === sequence) {
      result.value = data
      applied.value = selected
    }
  } catch (failure) {
    if (token === sequence) {
      result.value = undefined
      error.value = errorMessage(failure)
    }
  } finally {
    if (token === sequence) loading.value = false
  }
}
</script>

<template>
  <a-form class="business-panel business-row" layout="vertical" @submit="load()">
    <a-form-item label="业务月份" html-for="agency-month" required>
      <a-input id="agency-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-form-item label="代运营品牌" html-for="agency-projects" required>
      <a-select id="agency-projects" v-model:value="projectIds" mode="multiple" :options="projects"
        :loading="projectsLoading" option-filter-prop="label" />
    </a-form-item>
    <a-button type="primary" html-type="submit" :loading="loading" :disabled="!month || !projectIds.length">汇总代运营</a-button>
  </a-form>
  <a-alert v-if="error" :message="error" class="business-alert" type="error" show-icon />
  <section v-if="active" class="business-panel business-table" aria-label="代运营项目汇总">
    <div class="business-actions" role="status">
      <strong>代运营品牌月结 · {{ active.summary.matched_count }} 个项目</strong>
      <span>利润率 {{ active.summary.profit_margin_percent === null ? '—' : active.summary.profit_margin_percent + '%' }}</span>
    </div>
    <div class="business-actions agency-totals">
      <div v-for="metric in metrics" :key="metric.key">
        <strong>{{ metric.label }} {{ active.summary.metrics[metric.key].total ?? active.summary.metrics[metric.key].confirmed_subtotal ?? '—' }}</strong>
        <span class="muted">
          {{ active.summary.metrics[metric.key].total === null ? '元（确认小计）' : '元' }} ·
          缺失 {{ active.summary.metrics[metric.key].missing_count }} · 待复核 {{ active.summary.metrics[metric.key].stale_count }}
        </span>
      </div>
    </div>
    <a-table row-key="id" :columns="columns" :data-source="active.items" :loading="loading" :scroll="{ x: 650 }"
      :pagination="{ current: active.summary.page, pageSize: active.summary.page_size, total: active.summary.matched_count, showSizeChanger: false, onChange: load }">
      <template #bodyCell="{ column, record, text }">
        <span v-if="column.key === 'project'">{{ record.project_name }} <span class="muted">{{ record.project_code }}</span></span>
        <span v-else-if="text == null">{{ record.source_review_fields?.includes(metrics.find(item => item.key === column.key)?.field ?? '') ? '待复核' : '待补齐' }}</span>
      </template>
    </a-table>
  </section>
  <section v-if="active" class="business-panel" aria-label="公共与未归项目金额">
    <div class="business-actions">
      <strong>公共与未归项目金额</strong>
      <span class="muted">独立按业务月核对</span>
      <a-button :aria-expanded="showUnassigned" @click="showUnassigned = !showUnassigned">{{ showUnassigned ? '收起明细' : '查看分摊余额' }}</a-button>
    </div>
    <div class="business-actions agency-totals">
      <span>未分配人工 {{ active.unassigned.labor_unallocated_amount ?? '—' }} 元</span>
      <span>共享费用余额 {{ active.unassigned.shared_expense_unallocated_amount ?? '—' }} 元</span>
      <span>未归项目费用 {{ active.unassigned.expense_without_project_amount ?? '—' }} 元</span>
    </div>
    <AllocationBalancesPanel v-if="showUnassigned" :key="month" :default-month="month" />
  </section>
</template>

<style scoped>
.agency-totals { gap: 12px 24px; padding-block: 12px; }
.agency-totals > div { display: grid; gap: 4px; }
</style>
