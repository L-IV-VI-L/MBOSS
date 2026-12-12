<script setup lang="ts">
/** 按明确月份口径核对财务反馈，并沿原单号查看确切版本。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'

type Kind = 'SETTLEMENT' | 'INVOICE' | 'COLLECTION' | 'REFUND'
type Link = 'NOT_REQUIRED' | 'UNLINKED' | 'MATCHED' | 'MISSING' | 'AMBIGUOUS'
type Basis = 'BUSINESS' | 'SETTLEMENT'
interface Reference {
  id: number; revision_no: number; feedback_kind_code: Kind; financial_record_key: string
  business_period_month: string; settlement_period_month: string
}
interface Feedback extends Reference {
  related_financial_record_key: string | null; is_current: boolean; occurred_at: string; link_status: Link
  linked_feedback: Reference | null; recognized_income_amount: string | null; settlement_amount: string | null
  invoice_amount: string | null; collection_amount: string | null; tax_amount: string | null
}
interface Report {
  project_id: number; total_count: number; page: number; page_size: number; items: Feedback[]
  expected_collection: { id: number; revision_no: number; expected_collection_on: string } | null
}
interface Detail extends Feedback {
  project_id: number; source_system_code: string; source_record_key: string; source_version_key: string; source_line_key: string
  source_reference: string | null; correction_reason: string | null; history: (Reference & { is_current: boolean })[]
  history_total_count: number; history_page: number; history_page_size: number
}

const props = defineProps<{ projects: { id: number; name: string }[]; defaultMonth: string }>()
const base = '/api/preview/operating/collection-review/'
const filters = reactive<{ project?: number; month?: string; basis: Basis; kind?: Kind; link?: Link }>({ basis: 'BUSINESS' })
const projectOptions = computed(() => props.projects.map(project => ({ value: project.id, label: project.name })))
const month = computed(() => filters.month ?? props.defaultMonth)
const kindLabels: Record<Kind, string> = { SETTLEMENT: '结算', INVOICE: '开票', COLLECTION: '到账', REFUND: '退款' }
const linkLabels: Record<Link, string> = {
  NOT_REQUIRED: '结算单无关联', UNLINKED: '未填写关联单号', MATCHED: '已匹配', MISSING: '未找到有效关联', AMBIGUOUS: '同号待核对',
}
const choices = (labels: Record<string, string>) => Object.entries(labels).map(([value, label]) => ({ value, label }))
const basisChoices = choices({ BUSINESS: '业务月份', SETTLEMENT: '结算确认月份' })
const columns = [
  { key: 'feedback', title: '财务反馈', width: 194 }, { key: 'period', title: '归属月份', width: 162 },
  { key: 'amount', title: '反馈金额（元）', width: 175 }, { key: 'link', title: '关联核对', width: 206 },
  { key: 'action', title: '操作', width: 100 },
]
const report = ref<Report>()
const loading = ref(false)
const failure = ref('')
const applied = ref('')
let generation = 0
const query = computed(() => {
  if (!filters.project || !month.value || !/^\d{4}-\d{2}$/.test(month.value)) return ''
  const values = new URLSearchParams({ project_id: String(filters.project), period_month: `${month.value}-01`, month_basis: filters.basis })
  if (filters.kind) values.set('kind', filters.kind)
  if (filters.link) values.set('link_status', filters.link)
  return values.toString()
})
const visible = computed(() => query.value && query.value === applied.value ? report.value : undefined)
const detail = ref<Detail>()
const detailOpen = ref(false)
const detailLoading = ref(false)
const detailFailure = ref('')
let detailGeneration = 0

async function load(page = 1) {
  if (!query.value) return
  const id = ++generation
  const selected = query.value
  applied.value = selected
  loading.value = true
  failure.value = ''
  report.value = undefined
  try {
    const response = await request<Report>(`${base}?${selected}&page=${page}`)
    if (id === generation) report.value = response
  } catch (error) {
    if (id === generation) failure.value = errorMessage(error)
  } finally {
    if (id === generation) loading.value = false
  }
}

async function openDetail(id: number, page = 1, project = visible.value?.project_id) {
  if (!project) return
  const token = ++detailGeneration
  detailOpen.value = true
  detailLoading.value = true
  detailFailure.value = ''
  if (detail.value?.id !== id) detail.value = undefined
  try {
    const response = await request<Detail>(`${base}${id}/?project_id=${project}&history_page=${page}`)
    if (token === detailGeneration) detail.value = response
  } catch (error) {
    if (token === detailGeneration) detailFailure.value = errorMessage(error)
  } finally {
    if (token === detailGeneration) detailLoading.value = false
  }
}

function closeDetail() {
  detailGeneration += 1
  detailOpen.value = false
  detailLoading.value = false
  detail.value = undefined
}

function loadHistory(page: number) {
  if (detail.value) void openDetail(detail.value.id, page, detail.value.project_id)
}

function amounts(row: Feedback) {
  const byKind: Record<Kind, { label: string; value: string | null }[]> = {
    SETTLEMENT: [{ label: '确认收入', value: row.recognized_income_amount }, { label: '结款', value: row.settlement_amount }],
    INVOICE: [{ label: '开票', value: row.invoice_amount }],
    COLLECTION: [{ label: '到账', value: row.collection_amount }],
    REFUND: [{ label: '退款', value: row.collection_amount }],
  }
  return row.tax_amount === null ? byKind[row.feedback_kind_code] : [...byKind[row.feedback_kind_code], { label: '税额', value: row.tax_amount }]
}

const shortMonth = (value: string) => value.slice(0, 7)
</script>

<template>
  <form class="collection-filters" @submit.prevent="load()">
    <a-form-item label="品牌项目" html-for="collection-project" required>
      <a-select id="collection-project" v-model:value="filters.project" aria-label="品牌项目" :options="projectOptions"
        show-search option-filter-prop="label" placeholder="选择品牌项目" />
    </a-form-item>
    <a-form-item label="月份口径" html-for="collection-basis">
      <a-select id="collection-basis" v-model:value="filters.basis" aria-label="月份口径" :options="basisChoices" />
    </a-form-item>
    <a-form-item :label="filters.basis === 'BUSINESS' ? '业务月份' : '结算确认月份'" html-for="collection-month" required>
      <a-input id="collection-month" :value="month" type="month" @update:value="filters.month = $event" />
    </a-form-item>
    <a-form-item label="反馈类型" html-for="collection-kind">
      <a-select id="collection-kind" v-model:value="filters.kind" aria-label="反馈类型" :options="choices(kindLabels)" allow-clear placeholder="全部反馈" />
    </a-form-item>
    <a-form-item label="关联状态" html-for="collection-link">
      <a-select id="collection-link" v-model:value="filters.link" aria-label="关联状态" :options="choices(linkLabels)" allow-clear placeholder="全部状态" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!query" :loading="loading">查询反馈</a-button>
  </form>

  <a-alert v-if="failure && applied === query" type="error" :message="failure" class="business-alert" show-icon />
  <template v-if="visible">
    <div class="collection-summary">
      <span role="status">{{ visible.total_count }} 条已确认财务反馈</span>
      <span v-if="visible.expected_collection" class="muted">品牌月度预计回款日 {{ visible.expected_collection.expected_collection_on }} · 财务输入 V{{ visible.expected_collection.revision_no }} #{{ visible.expected_collection.id }}</span>
    </div>
    <a-table row-key="id" size="middle" :data-source="visible.items" :columns="columns" :pagination="false" :scroll="{ x: 837 }"
      :locale="{ emptyText: '所选月份及筛选范围暂无已确认反馈。' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'feedback'">
          <strong class="collection-key">{{ record.financial_record_key }}</strong>
          <div class="muted">{{ kindLabels[record.feedback_kind_code as Kind] }} · V{{ record.revision_no }}</div>
        </template>
        <template v-else-if="column.key === 'period'">
          <div>业务 {{ shortMonth(record.business_period_month) }}</div><div class="muted">结算 {{ shortMonth(record.settlement_period_month) }}</div>
        </template>
        <template v-else-if="column.key === 'amount'">
          <div v-for="value in amounts(record as Feedback)" :key="value.label">{{ value.label }} {{ value.value ?? '未提供' }}</div>
        </template>
        <template v-else-if="column.key === 'link'">
          <a-tag :color="record.link_status === 'MATCHED' ? 'success' : ['MISSING', 'AMBIGUOUS'].includes(record.link_status) ? 'warning' : undefined">
            {{ linkLabels[record.link_status as Link] }}
          </a-tag>
          <div v-if="record.related_financial_record_key" class="muted collection-key">{{ record.related_financial_record_key }}</div>
        </template>
        <a-button v-else-if="column.key === 'action'" type="link" size="small" @click="openDetail(record.id)">查看来源</a-button>
      </template>
    </a-table>
    <a-pagination v-if="visible.total_count > visible.page_size" class="collection-pages" :current="visible.page" :page-size="visible.page_size"
      :total="visible.total_count" :show-size-changer="false" @change="load" />
  </template>
  <p v-else-if="loading" class="muted" role="status">正在查询财务反馈…</p>
  <p v-else-if="!failure" class="muted">选择品牌和月份后查询已确认的财务反馈。</p>

  <a-modal :open="detailOpen" title="回款反馈来源" :footer="null" wrap-class-name="business-dialog" @cancel="closeDetail">
    <a-alert v-if="detailFailure" type="error" :message="detailFailure" class="business-alert" show-icon />
    <p v-if="detailLoading && !detail" class="muted" role="status">正在读取来源版本…</p>
    <template v-if="detail">
      <h3 class="collection-key">{{ detail.financial_record_key }} · {{ kindLabels[detail.feedback_kind_code] }}</h3>
      <p class="muted">V{{ detail.revision_no }} · #{{ detail.id }} · {{ detail.is_current ? '当前确认版' : '历史确认版' }}</p>
      <dl class="collection-detail">
        <dt>业务月份</dt><dd>{{ shortMonth(detail.business_period_month) }}</dd>
        <dt>结算确认月份</dt><dd>{{ shortMonth(detail.settlement_period_month) }}</dd>
        <dt>事实时刻</dt><dd>{{ formatDateTime(detail.occurred_at) }}（北京时间）</dd>
        <template v-for="entry in amounts(detail)" :key="entry.label"><dt>{{ entry.label }}（元）</dt><dd>{{ entry.value ?? '未提供' }}</dd></template>
        <dt>来源标识</dt><dd>{{ detail.source_system_code }} · {{ detail.source_record_key }} · {{ detail.source_version_key }} · {{ detail.source_line_key }}</dd>
        <dt v-if="detail.source_reference">来源说明</dt><dd v-if="detail.source_reference">{{ detail.source_reference }}</dd>
        <dt v-if="detail.correction_reason">更正说明</dt><dd v-if="detail.correction_reason">{{ detail.correction_reason }}</dd>
        <dt>关联单号</dt><dd>{{ detail.related_financial_record_key ?? '未填写' }} · {{ linkLabels[detail.link_status] }}</dd>
      </dl>
      <div v-if="detail.linked_feedback" class="collection-reference">
        <strong>当前匹配来源</strong>
        <div class="collection-key">{{ detail.linked_feedback.financial_record_key }} · {{ kindLabels[detail.linked_feedback.feedback_kind_code] }} · V{{ detail.linked_feedback.revision_no }}</div>
        <div class="muted">业务 {{ shortMonth(detail.linked_feedback.business_period_month) }} · 结算 {{ shortMonth(detail.linked_feedback.settlement_period_month) }}</div>
        <a-button type="link" :disabled="detailLoading" @click="openDetail(detail.linked_feedback.id, 1, detail.project_id)">查看关联来源</a-button>
      </div>
      <h3>已确认版本</h3>
      <ul class="business-list">
        <li v-for="version in detail.history" :key="version.id">
          <span>V{{ version.revision_no }} · #{{ version.id }} · 业务 {{ shortMonth(version.business_period_month) }} · 结算 {{ shortMonth(version.settlement_period_month) }}</span>
          <a-button type="link" size="small" :disabled="version.id === detail.id || detailLoading"
            @click="openDetail(version.id, detail.history_page, detail.project_id)">查看版本</a-button>
        </li>
      </ul>
      <a-pagination v-if="detail.history_total_count > detail.history_page_size" :current="detail.history_page" :page-size="detail.history_page_size"
        :total="detail.history_total_count" :show-size-changer="false" @change="loadHistory" />
    </template>
  </a-modal>
</template>

<style scoped>
.collection-filters { display: grid; grid-template-columns: minmax(172px, 1.35fr) repeat(4, minmax(124px, 1fr)) auto; align-items: end; gap: 12px; }
.collection-filters :deep(.ant-form-item) { margin-bottom: 0; }
.collection-summary { display: flex; flex-wrap: wrap; gap: 8px 16px; margin: 16px 0 8px; }
.collection-key, .collection-detail dd { overflow-wrap: anywhere; }
.collection-pages { margin-top: 12px; }
.collection-detail { display: grid; grid-template-columns: minmax(94px, max-content) minmax(0, 1fr); gap: 6px 12px; }
.collection-detail dd { margin: 0; }
.collection-reference { padding: 12px; margin-bottom: 14px; border: 1px solid var(--line); border-radius: var(--radius); }
@media (max-width: 960px) { .collection-filters { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 600px) { .collection-filters { grid-template-columns: minmax(0, 1fr); } }
</style>
