<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 经营看板展示月度项目结果及按实播业务日核对的主播、直播间数据。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import ProjectComparisonPanel from './ProjectComparisonPanel.vue'
import ProjectGmvChart from './ProjectGmvChart.vue'
import ProjectGmvSource, { type GmvSelection } from './ProjectGmvSource.vue'
import { gmvStatus, type GmvValue } from './project-gmv'
import { sourceReviewAffects, sourceReviewMessages, sourceReviewStatus, type MonthResultSourceReview, type ReviewField } from './month-result-source-review'
import './records.css'

const ProjectTargetGsvPanel = defineAsyncComponent(() => import('./ProjectTargetGsvPanel.vue'))
const AllocationBalancesPanel = defineAsyncComponent(() => import('./AllocationBalancesPanel.vue'))
const ProjectGmvTrend = defineAsyncComponent(() => import('./ProjectGmvTrend.vue'))
const ProjectMonthResultSeries = defineAsyncComponent(() => import('./ProjectMonthResultSeries.vue'))
const AgencyMonthResults = defineAsyncComponent(() => import('./AgencyMonthResults.vue'))

interface OverviewRow extends MonthResultSourceReview, GmvValue {
  id: number; project_name: string; project_code: string; department_name: string; health_code: string | null
  gsv: string | null; gsv_target: string | null; gsv_progress: string | null; metric_revision: number | null
  target_revision: number | null; result_revision: number | null; income: string | null; total_cost: string | null; profit: string | null
}
type OverviewMetricCode = 'gmv' | 'gsv' | 'gsv_target' | 'income' | 'total_cost' | 'profit'
interface OverviewMetric {
  total: string | null; confirmed_subtotal: string | null
  confirmed_count: number; missing_count: number; stale_count: number; zero_count: number
}
type CompletionStatus = 'COMPLETE' | 'NO_ROWS' | 'CAPPED' | 'TARGET_MISSING' | 'TARGET_ZERO' | 'TARGET_INVALID' | 'ACTUAL_MISSING'
interface OverviewCompletion {
  value: string | null; status_code: CompletionStatus
  eligible_count: number; target_missing_count: number; target_zero_count: number; actual_missing_count: number
  target_invalid_count?: number
}
interface OverviewSummary {
  matched_count: number; returned_count: number; is_capped: boolean
  metrics: Record<OverviewMetricCode, OverviewMetric>; gsv_completion: OverviewCompletion
}
interface Overview {
  items: OverviewRow[]; departments: { id: number; name: string }[]; summary: OverviewSummary
}
interface AnalysisRow {
  id: number; name: string; room_code: string | null; activity_count: number; active_seconds: string
  covered_seconds: string; amount: string | null; hourly_amount: string | null; rank: number | null
  status: 'COMPLETE' | 'INCOMPLETE' | 'OVERLAP'
  issues?: string[]; blocking_session_count?: number
}
interface AnalysisReport { items: AnalysisRow[]; benchmark: string | null; eligible_count: number }
interface AnalysisActivity {
  session_id: number; session_key: string; participant_id: number | null; room_name: string
  business_date: string; start_at: string; end_at: string
}
interface CaptureReference { id: number; revision_no: number; system: string; record_key: string; version_key: string; line_key: string }
interface AnalysisSource {
  session_id: number; start_at: string; end_at: string; metric_id: number; metric_revision: number
  attribution_id: number | null; attribution_revision: number | null; amount: string | null
  baseline_capture: CaptureReference | null; end_capture: CaptureReference; personal_gsv_capture: CaptureReference | null
  status: 'INCLUDED' | 'MISSING_VALUE' | 'SOURCE_SUPERSEDED' | 'METRIC_SUPERSEDED' | 'OVERLAP'
}
interface AnalysisBlocker {
  session_id: number; session_key: string; project_room_id: number; business_date: string | null
  start_at: string | null; end_at: string | null; status_code: string; issue_code: string
}
interface AnalysisDetail { item: AnalysisRow; activities: AnalysisActivity[]; sources: AnalysisSource[]; blockers?: AnalysisBlocker[] }
type ProjectChoice = { id: number; name: string; project_code: string }
const month = ref('')
const department = ref<number>()
const overviewProject = ref<number>()
const data = ref<Overview>()
const overviewDepartments = ref<Overview['departments']>([])
const appliedOverviewQuery = ref('')
const reviewRecord = ref<OverviewRow>()
const gmvSelection = ref<GmvSelection>()
const showGmvChart = ref(false)
const error = ref('')
const loading = ref(false)
let queryVersion = 0
const view = ref<'MONTH' | 'LIVE' | 'COMPARE' | 'TARGET' | 'BALANCES' | 'GMV_TREND' | 'RESULT_SERIES' | 'AGENCY'>('MONTH')
const analysisProject = ref<number>()
const analysisStart = ref('')
const analysisEnd = ref('')
const dimension = ref<'HOST' | 'ROOM'>('HOST')
const metric = ref<'GSV' | 'GMV'>('GSV')
const order = ref<'NAME' | 'HOURLY'>('NAME')
const projects = ref<ProjectChoice[]>()
const projectOptions = computed(() => projects.value?.map(item => ({ value: item.id, label: `${item.name} · ${item.project_code}` })) ?? [])
const overviewProjectOptions = computed(() => {
  const choices = new Map(projectOptions.value.map(item => [item.value, item]))
  for (const row of data.value?.items ?? []) {
    if (!choices.has(row.id)) choices.set(row.id, { value: row.id, label: `${row.project_name} · ${row.project_code}` })
  }
  return [...choices.values()]
})
const projectsLoading = ref(false)
const projectsError = ref('')
const analysisData = ref<AnalysisReport>()
const analysisError = ref('')
const analysisLoading = ref(false)
const detail = ref<AnalysisDetail>()
const detailOpen = ref(false)
const detailTitle = ref('')
const detailError = ref('')
const detailLoading = ref(false)
const detailPageSize = 8
const blockerPage = ref(1)
const activityPage = ref(1)
const sourcePage = ref(1)
const analysisUrl = '/api/preview/project-overview/operating-analysis/'
let analysisVersion = 0
let detailVersion = 0
let submittedQuery = ''
const health: Record<string, { label: string; color: string }> = {
  GREEN: { label: '绿灯', color: 'success' }, YELLOW: { label: '黄灯', color: 'warning' }, RED: { label: '红灯', color: 'error' },
}
const columns = [
  { key: 'project', title: '品牌项目', width: 200 }, { key: 'health', title: '健康度', width: 100 },
  { key: 'gmv', dataIndex: 'gmv', title: 'GMV（元）', width: 150, align: 'right' as const },
  { key: 'gsv', dataIndex: 'gsv', title: 'GSV（元）', width: 140, align: 'right' as const },
  { key: 'gsv_target', dataIndex: 'gsv_target', title: 'GSV 目标（元）', width: 140, align: 'right' as const },
  { key: 'progress', title: 'GSV 目标完成率', width: 128, align: 'right' as const },
  { key: 'income', dataIndex: 'income', title: '确认收入（元）', width: 140, align: 'right' as const },
  { key: 'total_cost', dataIndex: 'total_cost', title: '成本（元）', width: 125, align: 'right' as const },
  { key: 'profit', dataIndex: 'profit', title: '经营利润（元）', width: 135, align: 'right' as const },
]
const overviewReviewFields: Record<string, ReviewField | undefined> = {
  income: 'selected_income_amount', total_cost: 'total_cost', profit: 'profit_amount',
}
const overviewMetricLabels: Record<OverviewMetricCode, string> = {
  gmv: 'GMV', gsv: 'GSV', gsv_target: 'GSV 目标', income: '确认收入', total_cost: '总成本', profit: '经营利润',
}
const completionStatusLabels: Record<Exclude<CompletionStatus, 'COMPLETE'>, string> = {
  NO_ROWS: '所选范围暂无项目', CAPPED: '结果超过展示上限', TARGET_MISSING: '有品牌缺少确认目标',
  TARGET_ZERO: '有品牌的确认目标为零', TARGET_INVALID: '有品牌的确认目标待核对',
  ACTUAL_MISSING: '有品牌缺少确认 GSV',
}
const overviewQuery = computed(() => {
  if (!month.value) return ''
  const query = new URLSearchParams({ period_month: `${month.value}-01` })
  if (department.value) query.set('department_id', String(department.value))
  if (overviewProject.value) query.set('project_id', String(overviewProject.value))
  return query.toString()
})
const activeOverview = computed(() => appliedOverviewQuery.value === overviewQuery.value ? data.value : undefined)
const chartRows = computed(() => activeOverview.value?.items.map(row => ({ ...row, key: row.id, label: row.project_name })) ?? [])
const overviewSummary = computed(() => activeOverview.value?.summary)
const overviewCards = computed(() => {
  const summary = overviewSummary.value
  if (!summary) return []
  return (Object.keys(overviewMetricLabels) as OverviewMetricCode[]).map(code => {
    const facts = summary.metrics[code]
    return {
      code, label: overviewMetricLabels[code], facts, amount: facts.total ?? facts.confirmed_subtotal,
      amountLabel: facts.total !== null ? '筛选范围合计' : facts.confirmed_subtotal !== null ? '已确认小计' : '暂无确认金额',
    }
  })
})
const completion = computed(() => overviewSummary.value?.gsv_completion)
const completionStatus = computed(() => completion.value && completion.value.status_code !== 'COMPLETE'
  ? completionStatusLabels[completion.value.status_code] : '')
function overviewNeedsReview(record: MonthResultSourceReview, column: string) {
  const field = overviewReviewFields[column]
  return !!field && sourceReviewAffects(record, field)
}
function openGmvSource(row: OverviewRow) {
  if (!row.gmv_source) return
  gmvSelection.value = { ...row, projectId: row.id, label: `${row.project_name} · ${month.value}` }
}
const analysisColumns = computed(() => [
  ...(order.value === 'HOURLY' ? [{ key: 'rank', dataIndex: 'rank', title: '位次', width: 76 }] : []),
  { key: 'subject', title: dimension.value === 'HOST' ? '主播' : '直播间', width: 145 },
  ...(dimension.value === 'ROOM' ? [{ key: 'room_status', title: '核对状态', width: 185 }] : []),
  { key: 'active_seconds', title: '确认时长', width: 125 },
  { key: 'covered_seconds', title: '指标覆盖时长', width: 135 },
  { key: 'amount', dataIndex: 'amount', title: `已核对 ${metric.value}（元）`, width: 155, align: 'right' as const },
  { key: 'hourly', dataIndex: 'hourly_amount', title: `${metric.value} 小时均（元/小时）`, width: 170, align: 'right' as const },
  { key: 'source', title: '操作', width: 110 },
])
const sourceStatus = {
  INCLUDED: '已计入覆盖', MISSING_VALUE: '缺少所选指标', SOURCE_SUPERSEDED: '读数已更正，待重算',
  METRIC_SUPERSEDED: '经营区间已更正，待重做归因', OVERLAP: '时段冲突，待复核',
}
const roomIssueLabels: Record<string, string> = {
  NO_RECORDED_SESSION: '无实播记录',
  PENDING_SESSION: '有场次待确认',
  UNASSIGNED_BUSINESS_DAY: '有场次未归属业务日',
  INCOMPLETE_COVERAGE: '指标区间覆盖不完整',
  OVERLAP: '同一直播间时段重叠或区间超出实播',
}
const sessionStatusLabels: Record<string, string> = {
  DRAFT: '待确认', INCOMPLETE: '待补齐', CONFIRMED: '已确认', VOID: '已作废',
}
const visibleActivities = computed(() => detail.value?.activities.slice(
  (activityPage.value - 1) * detailPageSize, activityPage.value * detailPageSize,
))
const visibleBlockers = computed(() => detail.value?.blockers?.slice(
  (blockerPage.value - 1) * detailPageSize, blockerPage.value * detailPageSize,
))

function roomStatus(row: AnalysisRow): string {
  if (row.issues?.includes('NO_RECORDED_SESSION')) return roomIssueLabels.NO_RECORDED_SESSION
  return row.status === 'COMPLETE' ? '已核对' : '待核对'
}

function roomIssues(row: AnalysisRow): string[] {
  // 无实播记录已在标签显示，其余每个原因独立列出。
  return (row.issues ?? []).filter(code => code !== 'NO_RECORDED_SESSION').map(code => roomIssueLabels[code] ?? code)
}

function blockerTime(value: string | null): string {
  return value ? formatDateTime(value) : '待补齐'
}
const visibleSources = computed(() => detail.value?.sources.slice(
  (sourcePage.value - 1) * detailPageSize, sourcePage.value * detailPageSize,
))

function duration(value: string): string {
  const [integer, fraction] = value.split('.')
  const seconds = Number(integer)
  const remainder = fraction?.replace(/0+$/, '')
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds % 3600 / 60)
  const tail = seconds % 60
  const parts = []
  if (hours) parts.push(`${hours} 小时`)
  if (minutes) parts.push(`${minutes} 分`)
  if (tail || remainder || !parts.length) parts.push(`${tail}${remainder ? '.' + remainder : ''} 秒`)
  return parts.join(' ')
}

function sourceReference(capture: CaptureReference): string {
  return `#${capture.id} V${capture.revision_no} · ${capture.system} / ${capture.record_key} / ${capture.version_key} / ${capture.line_key}`
}

async function load() {
  const token = ++queryVersion
  const query = overviewQuery.value
  if (!query) { data.value = undefined; loading.value = false; return }
  loading.value = true
  error.value = ''
  try {
    const result = await request<Overview>(`/api/preview/project-overview/?${query}`)
    if (token === queryVersion) {
      data.value = result
      overviewDepartments.value = result.departments
      appliedOverviewQuery.value = query
    }
  } catch (failure) {
    if (token === queryVersion) { data.value = undefined; error.value = errorMessage(failure) }
  } finally { if (token === queryVersion) loading.value = false }
}

watch(overviewQuery, load)
watch(view, (mode) => { if (mode !== 'MONTH' && mode !== 'BALANCES') void loadProjects() })
async function loadProjects() {
  if (projects.value || projectsLoading.value) return
  projectsLoading.value = true
  projectsError.value = ''
  try { projects.value = (await request<{ items: ProjectChoice[] }>('/api/preview/projects/')).items }
  catch (failure) { projectsError.value = errorMessage(failure) }
  finally { projectsLoading.value = false }
}
watch([analysisProject, analysisStart, analysisEnd, dimension, metric, order], () => {
  ++analysisVersion
  analysisData.value = undefined
  analysisError.value = ''
  analysisLoading.value = false
  submittedQuery = ''
  closeDetail()
})
onMounted(async () => {
  void loadProjects()
  try {
    const options = await request<{ target_month: string; today: string }>('/api/preview/options/')
    month.value = options.target_month.slice(0, 7)
    analysisStart.value ||= options.target_month
    analysisEnd.value ||= options.today
  }
  catch (failure) { error.value = errorMessage(failure) }
})

async function loadAnalysis() {
  if (!analysisProject.value || !analysisStart.value || !analysisEnd.value) return
  const days = (Date.parse(analysisEnd.value) - Date.parse(analysisStart.value)) / 86_400_000
  if (!Number.isFinite(days) || days < 0 || days >= 93) {
    analysisError.value = '请选择起止顺序有效且最多 93 天的业务日期。'
    return
  }
  const query = new URLSearchParams({
    project_id: String(analysisProject.value), start_on: analysisStart.value, end_on: analysisEnd.value,
    dimension: dimension.value, metric: metric.value, order: order.value,
  }).toString()
  const token = ++analysisVersion
  analysisLoading.value = true
  analysisError.value = ''
  closeDetail()
  try {
    const result = await request<AnalysisReport>(`${analysisUrl}?${query}`)
    if (token === analysisVersion) {
      analysisData.value = result
      submittedQuery = query
    }
  } catch (failure) {
    if (token === analysisVersion) { analysisData.value = undefined; analysisError.value = errorMessage(failure) }
  } finally { if (token === analysisVersion) analysisLoading.value = false }
}

async function showDetail(row: AnalysisRow) {
  if (!submittedQuery) return
  const token = ++detailVersion
  detail.value = undefined
  detailError.value = ''
  blockerPage.value = 1
  activityPage.value = 1
  sourcePage.value = 1
  detailTitle.value = `${row.name} · 来源明细`
  detailOpen.value = true
  detailLoading.value = true
  try {
    const result = await request<AnalysisDetail>(`${analysisUrl}?${submittedQuery}&subject_id=${row.id}`)
    if (token === detailVersion) detail.value = result
  } catch (failure) {
    if (token === detailVersion) detailError.value = errorMessage(failure)
  } finally { if (token === detailVersion) detailLoading.value = false }
}

function closeDetail() {
  ++detailVersion
  detailOpen.value = false
  detail.value = undefined
}
</script>

<template>
  <div class="page-heading"><h1>经营看板</h1></div>
  <a-radio-group v-model:value="view" class="overview-views" aria-label="经营看板视图" button-style="solid">
    <a-radio-button value="MONTH">项目月度</a-radio-button>
    <a-radio-button value="AGENCY">代运营汇总</a-radio-button>
    <a-radio-button value="GMV_TREND">GMV 趋势</a-radio-button>
    <a-radio-button value="LIVE">实播分析</a-radio-button>
    <a-radio-button value="COMPARE">跨品牌对比</a-radio-button>
    <a-radio-button value="TARGET">分解目标核对</a-radio-button>
    <a-radio-button value="BALANCES">分摊余额核对</a-radio-button>
    <a-radio-button value="RESULT_SERIES">收入与经营利润</a-radio-button>
  </a-radio-group>
  <template v-if="view === 'MONTH'">
  <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error" />
  <a-alert v-if="projectsError" class="business-alert" type="warning" show-icon role="alert" :message="projectsError">
    <template #action><a-button size="small" @click="loadProjects">重试读取项目</a-button></template>
  </a-alert>
  <a-form class="business-panel business-row" layout="vertical" @submit="load">
    <a-form-item label="业务月份" html-for="project-overview-month"><a-input id="project-overview-month" v-model:value="month" type="month" /></a-form-item>
    <a-form-item label="月份部门归属" html-for="project-overview-dept">
      <a-select id="project-overview-dept" v-model:value="department" aria-label="月份部门归属" allow-clear
        :options="overviewDepartments.map(item => ({ value: item.id, label: item.name }))" placeholder="全部部门" />
    </a-form-item>
    <a-form-item label="品牌项目" html-for="project-overview-project">
      <a-select id="project-overview-project" v-model:value="overviewProject" aria-label="品牌项目" allow-clear show-search
        option-filter-prop="label" :options="overviewProjectOptions" :loading="projectsLoading"
        :not-found-content="projectsLoading ? '正在读取品牌项目' : '暂无可选品牌项目'" placeholder="全部品牌项目" />
    </a-form-item>
    <a-button html-type="submit" :disabled="!month" :loading="loading">刷新</a-button>
  </a-form>
  <section v-if="overviewSummary && !loading" class="business-panel" aria-label="月度经营汇总">
    <h2 class="overview-summary-heading">月度经营汇总</h2>
    <p class="muted overview-summary-scope" role="status">
      筛选命中 {{ overviewSummary.matched_count }} 个品牌项目，列出 {{ overviewSummary.returned_count }} 个。
    </p>
    <a-alert v-if="overviewSummary.is_capped" class="business-alert" type="warning" show-icon
      message="查询结果已截断"
      :description="`金额与覆盖数量对应已列出的 ${overviewSummary.returned_count} 个项目。可按部门或品牌缩小范围。`" />
    <div v-if="overviewSummary.returned_count" class="overview-summary-grid">
      <section v-for="card in overviewCards" :key="card.code" class="overview-summary-card" :aria-label="`汇总 ${card.label}`">
        <h3>{{ card.label }}</h3>
        <div v-if="card.amount !== null" class="overview-summary-value"><strong>{{ formatDecimal(card.amount) }}</strong> <span class="muted">元</span></div>
        <p class="muted">{{ card.amountLabel }}</p>
        <p class="muted">已确认 {{ card.facts.confirmed_count }} · 缺失 {{ card.facts.missing_count }} · 待复核 {{ card.facts.stale_count }}</p>
        <p v-if="card.facts.zero_count" class="muted">其中确认零值 {{ card.facts.zero_count }}</p>
      </section>
      <section v-if="completion" class="overview-summary-card" aria-label="汇总 GSV 完成率">
        <h3>GSV 完成率</h3>
        <div v-if="completion.value !== null" class="overview-summary-value"><strong>{{ formatDecimal(completion.value) }}%</strong></div>
        <p v-else class="muted">{{ completionStatus }}</p>
        <p class="muted">可计算 {{ completion.eligible_count }} · 目标缺失 {{ completion.target_missing_count }} · 目标为零 {{ completion.target_zero_count }}</p>
        <p class="muted">GSV 缺失 {{ completion.actual_missing_count }}<template v-if="completion.target_invalid_count"> · 目标待核对 {{ completion.target_invalid_count }}</template></p>
      </section>
    </div>
  </section>
  <section class="business-panel business-table" aria-label="已确认的项目经营数据">
    <div v-if="activeOverview?.items.length" class="business-actions">
      <a-button :aria-expanded="showGmvChart" @click="showGmvChart = !showGmvChart">{{ showGmvChart ? '收起品牌 GMV 图' : '查看品牌 GMV 图' }}</a-button>
    </div>
    <p v-if="activeOverview && !activeOverview.items.length && !loading" class="muted">所选月份、部门和品牌暂无有效项目。</p>
    <a-table v-else-if="activeOverview || loading" row-key="id" :data-source="activeOverview?.items ?? []" :columns="columns" :loading="loading" :pagination="false"
      :scroll="{ x: 1290 }" :locale="{ emptyText: '此月份和部门暂无项目' }">
      <template #bodyCell="{ column, record, text }">
        <template v-if="column.key === 'project'">
          <strong>{{ record.project_name }}</strong><br><span class="muted">{{ record.project_code }} · {{ record.department_name }}</span>
          <div v-if="sourceReviewStatus(record)">
            <a-button type="link" size="small" @click="reviewRecord = record">查看待复核来源</a-button>
          </div>
        </template>
        <template v-else-if="column.key === 'health'">
          <a-tag v-if="health[record.health_code]" :color="health[record.health_code]?.color">{{ health[record.health_code]?.label }}</a-tag>
          <span v-else class="muted">未标记</span>
        </template>
        <template v-else-if="column.key === 'gmv'">
          <span :class="{ muted: record.gmv === null }">{{ formatDecimal(record.gmv, { empty: gmvStatus[record.gmv_status as GmvValue['gmv_status']] }) }}</span>
          <div v-if="record.gmv_source"><a-button type="link" size="small" @click="openGmvSource(record)">查看 GMV 来源</a-button></div>
        </template>
        <span v-else-if="column.key === 'progress'">{{ record.gsv_progress === null ? '待确认' : formatDecimal(record.gsv_progress) + '%' }}</span>
        <span v-else-if="overviewNeedsReview(record, column.key)" class="muted">待复核</span>
        <template v-else>
          <span>{{ formatDecimal(text, { empty: '待确认' }) }}</span><br v-if="text !== null" />
          <span v-if="text !== null" class="muted">V{{ column.key === 'gsv' ? record.metric_revision : column.key === 'gsv_target' ? record.target_revision : record.result_revision }}</span>
        </template>
      </template>
    </a-table>
  </section>
  <ProjectGmvChart v-if="showGmvChart && chartRows.length && !loading" title="本月各品牌 GMV" :items="chartRows" />
  <ProjectGmvSource :selection="gmvSelection" @close="gmvSelection = undefined" />
  <a-modal v-if="reviewRecord" :open="true" title="月结采用来源待复核" :footer="null" :width="560"
    wrap-class-name="business-dialog" @cancel="reviewRecord = undefined">
    <p><strong>{{ reviewRecord.project_name }}</strong> · 月结 V{{ reviewRecord.result_revision }}</p>
    <ul class="business-list">
      <li v-for="reason in sourceReviewMessages(reviewRecord)" :key="reason">{{ reason }}</li>
    </ul>
  </a-modal>
  </template>

  <ProjectComparisonPanel v-else-if="view === 'COMPARE'" :default-month="month" :projects="projects ?? []"
    :projects-loading="projectsLoading" :projects-error="projectsError" @retry-projects="loadProjects" />
  <ProjectGmvTrend v-else-if="view === 'GMV_TREND'" :default-month="month" :default-project="overviewProject"
    :projects="overviewProjectOptions" />

  <ProjectTargetGsvPanel v-else-if="view === 'TARGET'" :default-month="month" :projects="projects ?? []"
    :projects-loading="projectsLoading" :projects-error="projectsError" @retry-projects="loadProjects" />

  <AllocationBalancesPanel v-else-if="view === 'BALANCES'" :default-month="month" />
  <AgencyMonthResults v-else-if="view === 'AGENCY'" :default-month="month" :projects="overviewProjectOptions" :projects-loading="projectsLoading" />

  <ProjectMonthResultSeries v-else-if="view === 'RESULT_SERIES'" :default-month="month" :projects="overviewProjectOptions"
    :projects-loading="projectsLoading" :projects-error="projectsError" @retry-projects="loadProjects" />

  <template v-else>
    <a-alert v-if="projectsError || analysisError" class="business-alert" type="error" show-icon role="alert"
      :message="projectsError || analysisError" />
    <a-form class="business-panel business-row" layout="vertical" @submit="loadAnalysis">
      <a-form-item label="品牌项目" html-for="analysis-project">
        <a-select id="analysis-project" v-model:value="analysisProject" aria-label="品牌项目" show-search
          option-filter-prop="label" :loading="projectsLoading" placeholder="选择品牌项目"
          :options="projectOptions" />
      </a-form-item>
      <a-form-item label="起始业务日" html-for="analysis-start">
        <a-input id="analysis-start" v-model:value="analysisStart" type="date" />
      </a-form-item>
      <a-form-item label="结束业务日" html-for="analysis-end">
        <a-input id="analysis-end" v-model:value="analysisEnd" type="date" />
      </a-form-item>
      <a-form-item label="对比对象" html-for="analysis-dimension">
        <a-select id="analysis-dimension" v-model:value="dimension" aria-label="对比对象"
          :options="[{ value: 'HOST', label: '主播' }, { value: 'ROOM', label: '直播间' }]" />
      </a-form-item>
      <a-form-item label="经营指标" html-for="analysis-metric">
        <a-select id="analysis-metric" v-model:value="metric" aria-label="经营指标"
          :options="[{ value: 'GSV', label: 'GSV' }, { value: 'GMV', label: 'GMV' }]" />
      </a-form-item>
      <a-form-item label="排序方式" html-for="analysis-order">
        <a-select id="analysis-order" v-model:value="order" aria-label="排序方式"
          :options="[{ value: 'NAME', label: '按名称' }, { value: 'HOURLY', label: '按小时均，同值同位' }]" />
      </a-form-item>
      <a-button type="primary" html-type="submit" :disabled="!analysisProject || !analysisStart || !analysisEnd" :loading="analysisLoading">
        查询实播分析
      </a-button>
    </a-form>
    <section v-if="analysisData || analysisLoading" class="business-panel business-table" aria-label="实播经营对比">
      <div v-if="analysisData" class="analysis-summary" aria-live="polite">
        <div class="analysis-benchmark">
          <span>{{ metric }} 范围小时均</span>
          <strong>{{ analysisData.benchmark ?? '暂无' }}</strong>
          <span v-if="analysisData.benchmark !== null">元/小时</span>
        </div>
        <p class="muted">
          {{ dimension === 'ROOM' ? '按查询期内有效的直播间列示，经营数据按实播业务日核对。' : '按已确认的实播业务日纳入整段。' }}
          范围小时均按完整覆盖且无重叠的 {{ analysisData.eligible_count }} 个对象的总金额除以总时长计算。位次仅供经营对比。
        </p>
      </div>
      <p v-if="dimension === 'ROOM' && analysisData && !analysisData.items.length && !analysisLoading" class="muted">
        所选范围暂无有效的直播间关联。
      </p>
      <a-table v-else row-key="id" :data-source="analysisData?.items ?? []" :columns="analysisColumns" :loading="analysisLoading"
        :pagination="{ pageSize: 12, showSizeChanger: false }" :scroll="{ x: dimension === 'ROOM' ? 1120 : 920 }"
        :locale="{ emptyText: '所选范围暂无已确认的实播或主播参与' }">
        <template #bodyCell="{ column, record, text }">
          <template v-if="column.key === 'subject'">
            <strong>{{ record.name }}</strong><br>
            <span class="muted">
              {{ record.room_code ? record.room_code + ' · ' : '' }}{{ dimension === 'ROOM' ? '已确认 ' : '' }}{{ record.activity_count }} 段
            </span>
          </template>
          <template v-else-if="column.key === 'room_status'">
            <a-tag :color="record.status === 'COMPLETE' ? 'success' : record.issues?.includes('NO_RECORDED_SESSION') ? undefined : 'warning'">
              {{ roomStatus(record) }}
            </a-tag>
            <ul v-if="roomIssues(record).length" class="analysis-room-issues muted">
              <li v-for="issue in roomIssues(record)" :key="issue">{{ issue }}</li>
            </ul>
            <div v-if="record.blocking_session_count" class="muted">{{ record.blocking_session_count }} 场待核对</div>
          </template>
          <span v-else-if="column.key === 'active_seconds'">{{ dimension === 'ROOM' && !record.activity_count ? '—' : duration(record.active_seconds) }}</span>
          <span v-else-if="column.key === 'covered_seconds'">{{ dimension === 'ROOM' && !record.activity_count ? '—' : duration(record.covered_seconds) }}</span>
          <template v-else-if="column.key === 'amount' && dimension === 'ROOM'">
            <span v-if="record.amount === null" class="muted">暂无确认金额</span>
            <template v-else>
              <span>{{ formatDecimal(record.amount) }}</span>
              <div v-if="record.status !== 'COMPLETE'" class="muted">已确认小计</div>
            </template>
          </template>
          <span v-else-if="column.key === 'hourly' && record.status !== 'COMPLETE'" class="muted">
            {{ dimension === 'ROOM' ? '未计算' : record.status === 'OVERLAP' ? '时段重叠待核对' : '覆盖待补齐' }}
          </span>
          <a-button v-else-if="column.key === 'source'" type="link" @click="showDetail(record)">查看来源</a-button>
          <span v-else-if="column.key === 'amount' || column.key === 'hourly'">{{ formatDecimal(text) }}</span>
          <span v-else>{{ text ?? '—' }}</span>
        </template>
      </a-table>
    </section>
    <a-modal v-if="detailOpen" :open="true" :title="detailTitle" :footer="null" :width="760"
      wrap-class-name="business-dialog" @cancel="closeDetail">
      <a-alert v-if="detailError" type="error" show-icon role="alert" :message="detailError" />
      <a-spin :spinning="detailLoading">
        <template v-if="detail">
          <template v-if="dimension === 'ROOM'">
            <section class="analysis-room-summary" aria-label="直播间核对概况">
              <div class="business-actions">
                <strong>{{ detail.item.name }}<template v-if="detail.item.room_code"> · {{ detail.item.room_code }}</template></strong>
                <a-tag :color="detail.item.status === 'COMPLETE' ? 'success' : detail.item.issues?.includes('NO_RECORDED_SESSION') ? undefined : 'warning'">
                  {{ roomStatus(detail.item) }}
                </a-tag>
              </div>
              <div class="muted">业务日 {{ analysisStart }} 至 {{ analysisEnd }}</div>
              <ul v-if="roomIssues(detail.item).length" class="analysis-room-issues muted">
                <li v-for="issue in roomIssues(detail.item)" :key="issue">{{ issue }}</li>
              </ul>
              <p v-if="detail.item.amount === null" class="muted">暂无确认金额</p>
              <p v-else-if="detail.item.status !== 'COMPLETE'">已确认小计 {{ metric }} {{ formatDecimal(detail.item.amount) }} 元</p>
            </section>
            <section v-if="detail.blockers?.length" aria-label="待核对场次">
              <h2 class="analysis-detail-heading">待核对场次</h2>
              <ul class="business-list analysis-evidence">
                <li v-for="item in visibleBlockers" :key="`${item.session_id}-${item.issue_code}`">
                  <strong>{{ roomIssueLabels[item.issue_code] ?? item.issue_code }}</strong>
                  <div>{{ item.business_date ?? '业务日未归属' }} · {{ detail.item.name }}</div>
                  <div class="muted">北京时间 {{ blockerTime(item.start_at) }} 至 {{ blockerTime(item.end_at) }}</div>
                  <div class="muted">
                    实播 #{{ item.session_id }} · {{ item.session_key }} · 直播间关联 #{{ item.project_room_id }} ·
                    {{ sessionStatusLabels[item.status_code] ?? item.status_code }}
                  </div>
                </li>
              </ul>
              <a-pagination v-if="detail.blockers.length > detailPageSize" v-model:current="blockerPage" size="small"
                :total="detail.blockers.length" :page-size="detailPageSize" :show-size-changer="false" />
            </section>
          </template>
          <h2 class="analysis-detail-heading">确认时段</h2>
          <p v-if="dimension === 'ROOM' && !detail.activities.length" class="muted">该直播间在所选业务日内暂无确认时段。</p>
          <ul v-else class="business-list analysis-evidence">
            <li v-for="item in visibleActivities" :key="item.participant_id ?? item.session_id">
              <strong>{{ item.business_date }} · {{ item.room_name }}</strong>
              <div>{{ formatDateTime(item.start_at) }} 至 {{ formatDateTime(item.end_at) }}</div>
              <div class="muted">实播 #{{ item.session_id }} · {{ item.session_key }}<template v-if="item.participant_id"> · 参与 #{{ item.participant_id }}</template></div>
            </li>
          </ul>
          <a-pagination v-if="detail.activities.length > detailPageSize" v-model:current="activityPage" size="small"
            :total="detail.activities.length" :page-size="detailPageSize" :show-size-changer="false" />
          <h2 class="analysis-detail-heading">确认指标来源</h2>
          <p v-if="!detail.sources.length" class="muted">
            {{ dimension === 'ROOM' ? '所选业务日暂无确认的直播间经营区间。' : '当前时段暂无确认区间或个人归因。' }}
          </p>
          <ul v-else class="business-list analysis-evidence">
            <li v-for="source in visibleSources" :key="source.attribution_id ?? source.metric_id">
              <strong>{{ sourceStatus[source.status] }}</strong><span v-if="source.amount !== null"> · {{ metric }} {{ formatDecimal(source.amount) }} 元</span>
              <div>{{ formatDateTime(source.start_at) }} 至 {{ formatDateTime(source.end_at) }}</div>
              <div class="muted">实播 #{{ source.session_id }} · 经营区间 #{{ source.metric_id }} V{{ source.metric_revision }}<template v-if="source.attribution_id"> · 归因 #{{ source.attribution_id }} V{{ source.attribution_revision }}</template></div>
              <div class="muted" v-if="source.baseline_capture">基线读数 {{ sourceReference(source.baseline_capture) }}</div>
              <div class="muted">结束读数 {{ sourceReference(source.end_capture) }}</div>
              <div class="muted" v-if="source.personal_gsv_capture">个人 GSV {{ sourceReference(source.personal_gsv_capture) }}</div>
            </li>
          </ul>
          <a-pagination v-if="detail.sources.length > detailPageSize" v-model:current="sourcePage" size="small"
            :total="detail.sources.length" :page-size="detailPageSize" :show-size-changer="false" />
        </template>
      </a-spin>
    </a-modal>
  </template>
</template>

<style scoped>
.overview-summary-heading { margin: 0; font-size: 17px; font-weight: 600; }
.overview-summary-scope { margin: 4px 0 0; }
.overview-summary-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(172px, 1fr)); gap: 12px; margin-top: 12px; }
.overview-summary-card { min-width: 0; padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); overflow-wrap: anywhere; }
.overview-summary-card h3 { margin: 0 0 8px; font-size: 15px; font-weight: 600; }
.overview-summary-card p { margin: 4px 0 0; }
.overview-summary-value { font-variant-numeric: tabular-nums; }
.overview-summary-value strong { color: var(--ink); font-size: 20px; }
.analysis-summary { margin-bottom: 16px; }
.analysis-summary p { margin: 8px 0 0; }
.analysis-benchmark { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; }
.analysis-benchmark strong { color: var(--ink); font-size: 23px; font-variant-numeric: tabular-nums; }
.analysis-detail-heading { margin: 12px 0 0; font-size: 15px; font-weight: 600; }
.analysis-evidence { overflow-wrap: anywhere; }
.analysis-room-issues { margin: 4px 0; padding-inline-start: 16px; }
.analysis-room-summary { padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); overflow-wrap: anywhere; }
.analysis-room-summary p { margin: 4px 0 0; }
@media (max-width: 600px) {
  .overview-summary-grid { grid-template-columns: minmax(0, 1fr); }
  .overview-views { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .overview-views :deep(.ant-radio-button-wrapper) { min-height: 44px; height: auto; line-height: 42px; text-align: center; border: 1px solid var(--line); border-radius: 8px; }
  .overview-views :deep(.ant-radio-button-wrapper::before) { display: none; }
}
</style>
