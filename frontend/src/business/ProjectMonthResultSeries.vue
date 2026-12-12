<script setup lang="ts">
/** 按同一组历史归属条件核对确认收入和经营利润。 */
import { computed, onMounted, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import MonthResultSnapshot, { type FrozenMonthResult } from './MonthResultSnapshot.vue'

type Metric = 'income' | 'profit'
type AmountStatus = 'CONFIRMED' | 'NEEDS_REVIEW' | 'MISSING'
interface Coverage {
  total: string | null; confirmed_subtotal: string | null
  confirmed_count: number; missing_count: number; stale_count: number; zero_count: number
}
interface Summary {
  matched_count: number; returned_count: number; is_capped: boolean; metrics: Record<Metric, Coverage>
}
interface MonthSummary extends Summary { period_month: string }
interface Row {
  project_id: number; project_name: string; project_code: string; department_name: string
  project_status_code: string; grade_code: string | null; period_month: string
  attribution_code: 'FROZEN_RESULT' | 'MONTH_PROJECT_VERSION'
  result_id: number | null; result_revision: number | null; result_basis_code: string | null
  income: string | null; profit: string | null; income_status: AmountStatus; profit_status: AmountStatus
}
interface Report {
  start_month: string; end_month: string; summary: Summary; months: MonthSummary[]
  departments: { id: number; name: string }[]; grades: string[]; items: Row[]
}

const props = defineProps<{
  defaultMonth: string; projects: { value: number; label: string }[]; projectsLoading?: boolean; projectsError?: string
}>()
defineEmits<{ retryProjects: [] }>()
const base = '/api/preview/project-overview/month-result-series/'
const start = ref(props.defaultMonth)
const end = ref(props.defaultMonth)
const project = ref<number>()
const department = ref<number>()
const status = ref<string>()
const grade = ref<string>()
const applied = ref('')
const report = ref<Report>()
const loading = ref(false)
const failure = ref('')
let queryVersion = 0
const selected = ref<Row>()
const snapshot = ref<FrozenMonthResult>()
const snapshotLoading = ref(false)
const snapshotError = ref('')
let snapshotVersion = 0

const amountNames = { income: '确认收入', profit: '经营利润' }
const metricKeys = ['income', 'profit'] as const
const statusNames: Record<string, string> = { ONGOING: '存续', ENDED: '结束' }
const statuses = Object.entries(statusNames).map(([value, label]) => ({ value, label }))
const amountStatuses: Record<AmountStatus, string> = { CONFIRMED: '已确认', NEEDS_REVIEW: '待复核', MISSING: '缺失' }
const columns = [
  { key: 'month', title: '业务月', width: 112 }, { key: 'project', title: '品牌项目', width: 220 },
  { key: 'department', dataIndex: 'department_name', title: '历史归属部门', width: 155 },
  { key: 'status', title: '项目状态与等级', width: 140 },
  { key: 'income', title: '确认收入（元）', width: 145, align: 'right' as const },
  { key: 'profit', title: '经营利润（元）', width: 145, align: 'right' as const },
  { key: 'source', title: '月结版本', width: 148 },
]
const monthlyColumns = [
  { key: 'month', title: '业务月', width: 120 },
  { key: 'income', title: '确认收入（元）', width: 270 },
  { key: 'profit', title: '经营利润（元）', width: 270 },
]
const monthRange = /^\d{4}-(?:0[1-9]|1[0-2])$/
const query = computed(() => {
  if (!monthRange.test(start.value) || !monthRange.test(end.value)) return ''
  const params = new URLSearchParams({ start_month: start.value + '-01', end_month: end.value + '-01' })
  if (project.value) params.set('project_id', String(project.value))
  if (department.value) params.set('department_id', String(department.value))
  if (status.value) params.set('project_status_code', status.value)
  if (grade.value) params.set('grade_code', grade.value)
  return params.toString()
})
const active = computed(() => applied.value === query.value ? report.value : undefined)
const departments = computed(() => {
  const options = (report.value?.departments ?? []).map(item => ({ label: item.name, value: item.id }))
  if (department.value && !options.some(item => item.value === department.value)) {
    options.push({ label: `部门 #${department.value}`, value: department.value })
  }
  return options
})
const grades = computed(() => [...new Set([...(report.value?.grades ?? []), ...(grade.value ? [grade.value] : [])])]
  .map(value => ({ value, label: value })))
const overviewProjects = computed(() => {
  const options = new Map(props.projects.map(row => [row.value, row]))
  for (const row of report.value?.items ?? []) {
    if (!options.has(row.project_id)) options.set(row.project_id, { value: row.project_id, label: `${row.project_name} · ${row.project_code}` })
  }
  return [...options.values()]
})
const chartScale = computed(() => {
  const totals = (active.value?.months ?? []).flatMap(row => metricKeys.map(key => row.metrics[key].total))
    .filter((value): value is string => value !== null).map(Number)
  return { max: Math.max(0, ...totals.map(Math.abs)), signed: totals.some(value => value < 0) }
})

function coverageLabel(metric: Coverage) {
  return metric.total !== null ? '筛选范围合计' : metric.confirmed_subtotal !== null ? '已确认小计' : '暂无确认金额'
}

function rowAmount(row: Row, key: Metric) {
  return row[key] ?? amountStatuses[row[`${key}_status`]]
}

function chartBar(amount: string) {
  // 仅条形长度使用浏览器数值；金额及合计始终采用服务返回的十进制文本。
  const value = Number(amount)
  return { width: chartScale.value.max ? Math.abs(value) / chartScale.value.max * 100 : 0, negative: value < 0, zero: value === 0 }
}

watch(query, () => {
  queryVersion += 1
  failure.value = ''
  loading.value = false
  closeSnapshot()
})
watch(() => props.defaultMonth, value => {
  if (!start.value && !end.value && value) {
    start.value = end.value = value
    void load()
  }
})
onMounted(() => { if (query.value) void load() })

async function load() {
  const scope = query.value
  if (!scope || loading.value) return
  failure.value = ''
  const [startYear, startMonth] = start.value.split('-').map(Number)
  const [endYear, endMonth] = end.value.split('-').map(Number)
  const span = (endYear! - startYear!) * 12 + endMonth! - startMonth!
  if (span < 0 || span >= 12) {
    failure.value = '起止月份须顺序填写，最多查询连续 12 个月。'
    return
  }
  const token = ++queryVersion
  applied.value = ''
  loading.value = true
  try {
    const result = await request<Report>(base + '?' + scope)
    if (token === queryVersion) {
      report.value = result
      applied.value = scope
    }
  } catch (error) {
    if (token === queryVersion) failure.value = errorMessage(error)
  } finally { if (token === queryVersion) loading.value = false }
}

async function showSnapshot(row: Row) {
  if (!active.value || !row.result_id) return
  const token = ++snapshotVersion
  selected.value = row
  snapshot.value = undefined
  snapshotError.value = ''
  snapshotLoading.value = true
  try {
    const result = await request<FrozenMonthResult>(`/api/preview/month-results/${row.result_id}/snapshot/?project_id=${row.project_id}`)
    if (token === snapshotVersion) snapshot.value = result
  } catch (error) {
    if (token === snapshotVersion) snapshotError.value = errorMessage(error)
  } finally { if (token === snapshotVersion) snapshotLoading.value = false }
}

function closeSnapshot() {
  snapshotVersion += 1
  selected.value = undefined
  snapshot.value = undefined
  snapshotLoading.value = false
  snapshotError.value = ''
}
</script>

<template>
  <a-alert v-if="failure" class="business-alert" type="error" show-icon role="alert" :message="failure" />
  <a-alert v-if="projectsError" class="business-alert" type="warning" show-icon role="alert" :message="projectsError">
    <template #action><a-button size="small" @click="$emit('retryProjects')">重试读取项目</a-button></template>
  </a-alert>
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="load">
    <a-form-item label="起始月" html-for="result-series-start" required><a-input id="result-series-start" v-model:value="start" type="month" /></a-form-item>
    <a-form-item label="结束月" html-for="result-series-end" required><a-input id="result-series-end" v-model:value="end" type="month" /></a-form-item>
    <a-form-item label="历史归属部门" html-for="result-series-department">
      <a-select id="result-series-department" v-model:value="department" aria-label="历史归属部门" allow-clear show-search option-filter-prop="label"
        :options="departments" placeholder="全部部门" />
    </a-form-item>
    <a-form-item label="品牌项目" html-for="result-series-project">
      <a-select id="result-series-project" v-model:value="project" aria-label="品牌项目" allow-clear show-search option-filter-prop="label"
        :options="overviewProjects" :loading="projectsLoading" placeholder="全部品牌项目" />
    </a-form-item>
    <a-form-item label="项目状态" html-for="result-series-status">
      <a-select id="result-series-status" v-model:value="status" aria-label="项目状态" allow-clear :options="statuses" placeholder="全部状态" />
    </a-form-item>
    <a-form-item label="项目等级" html-for="result-series-grade">
      <a-select id="result-series-grade" v-model:value="grade" aria-label="项目等级" allow-clear show-search option-filter-prop="label"
        :options="grades" placeholder="全部等级" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!query" :loading="loading">查询收入与经营利润</a-button>
  </a-form>
  <p v-if="loading" class="series-feedback muted" role="status">正在读取所选月份的经营结果。</p>
  <template v-if="active && !loading">
    <section class="business-panel" aria-label="收入与利润汇总">
      <h2 class="series-heading">收入与利润汇总</h2>
      <p class="muted series-feedback" role="status">
        {{ active.start_month.slice(0, 7) }} 至 {{ active.end_month.slice(0, 7) }} ·
        命中 {{ active.summary.matched_count }} 条品牌月度记录 · 列出 {{ active.summary.returned_count }} 条
      </p>
      <a-alert v-if="active.summary.is_capped" class="business-alert" type="warning" show-icon
        message="查询结果已截断，小计仅采用已列出的确认金额。" />
      <dl class="series-summary">
        <div v-for="key in metricKeys" :key="key">
          <dt>{{ amountNames[key] }}</dt>
          <dd v-if="active.summary.metrics[key].confirmed_subtotal !== null"><strong>{{ active.summary.metrics[key].total ?? active.summary.metrics[key].confirmed_subtotal }}</strong> 元</dd>
          <dd class="muted">{{ coverageLabel(active.summary.metrics[key]) }}</dd>
          <dd class="muted">
            已确认 {{ active.summary.metrics[key].confirmed_count }} · 缺失 {{ active.summary.metrics[key].missing_count }} ·
            待复核 {{ active.summary.metrics[key].stale_count }} · 确认零 {{ active.summary.metrics[key].zero_count }}
          </dd>
        </div>
      </dl>
    </section>
    <section class="business-panel business-table" aria-label="按月确认收入与经营利润">
      <h2 class="series-heading">按月确认收入与经营利润</h2>
      <a-table row-key="period_month" :columns="monthlyColumns" :data-source="active.months" :pagination="false" :scroll="{ x: 660 }">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'month'">
            <strong>{{ record.period_month.slice(0, 7) }}</strong>
            <div class="muted">{{ record.returned_count }} / {{ record.matched_count }} 条</div>
          </template>
          <template v-else-if="column.key === 'income' || column.key === 'profit'">
            <template v-for="entry in [record.metrics[column.key] as Coverage]" :key="column.key">
              <strong v-if="entry.confirmed_subtotal !== null">{{ entry.total ?? entry.confirmed_subtotal }}</strong>
              <span v-if="entry.confirmed_subtotal !== null" class="muted"> · </span>
              <span class="muted">{{ coverageLabel(entry) }}</span>
              <div v-if="entry.total !== null" class="series-track" :class="{ 'series-track-signed': chartScale.signed }" aria-hidden="true">
                <span class="series-bar" :class="chartBar(entry.total)" :style="{ '--bar-width': chartBar(entry.total).width + '%' }" />
              </div>
              <div class="muted">已确认 {{ entry.confirmed_count }} · 缺失 {{ entry.missing_count }} · 待复核 {{ entry.stale_count }} · 确认零 {{ entry.zero_count }}</div>
            </template>
          </template>
        </template>
      </a-table>
    </section>
    <section class="business-panel business-table" aria-label="品牌月度结果">
      <h2 class="series-heading">品牌月度结果</h2>
      <p v-if="!active.items.length" class="muted series-feedback">所选范围暂无品牌月度结果。</p>
      <a-table v-else :row-key="(row: Row) => row.project_id + '-' + row.period_month" :columns="columns" :data-source="active.items"
        :pagination="{ pageSize: 12, showSizeChanger: false }" :scroll="{ x: 1065 }">
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'month'">{{ record.period_month.slice(0, 7) }}</span>
          <template v-else-if="column.key === 'project'">
            <strong>{{ record.project_name }}</strong>
            <div class="muted">{{ record.project_code }}</div>
          </template>
          <template v-else-if="column.key === 'department'">
            {{ record.department_name }}
            <div class="muted">{{ record.attribution_code === 'FROZEN_RESULT' ? '月结冻结归属' : '当月项目归属' }}</div>
          </template>
          <template v-else-if="column.key === 'status'">
            {{ statusNames[record.project_status_code] ?? record.project_status_code }}<div class="muted">{{ record.grade_code ?? '未登记等级' }}</div>
          </template>
          <span v-else-if="column.key === 'income' || column.key === 'profit'" :class="{ muted: record[column.key] === null }">
            {{ rowAmount(record, column.key) }}
          </span>
          <template v-else-if="column.key === 'source'">
            <template v-if="record.result_id">
              <div class="muted">结果 #{{ record.result_id }} · V{{ record.result_revision }}</div>
              <a-button type="link" size="small" @click="showSnapshot(record)">查看月结快照</a-button>
            </template>
            <span v-else class="muted">暂无确认月结</span>
          </template>
        </template>
      </a-table>
    </section>
  </template>
  <MonthResultSnapshot :open="!!selected" :snapshot="snapshot" :project-name="selected?.project_name"
    :loading="snapshotLoading" :error="snapshotError" @close="closeSnapshot" @retry="selected && showSnapshot(selected)" />
</template>

<style scoped>
.series-heading { margin: 0 0 12px; font-size: 17px; font-weight: 600; }
.series-feedback { margin: 8px 0; }
.series-summary { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 12px 0 0; }
.series-summary > div { padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); overflow-wrap: anywhere; }
.series-summary dt { font-weight: 550; }
.series-summary dd { margin: 4px 0 0; font-variant-numeric: tabular-nums; }
.series-summary dd strong { font-size: 20px; }
.series-track { position: relative; height: 6px; margin-block: 6px; border-radius: 4px; background: var(--canvas); }
.series-bar { position: absolute; inset-block: 0; inset-inline-start: 0; width: var(--bar-width); border-radius: 4px; background: var(--primary); }
.series-track-signed .series-bar { inset-inline-start: 50%; width: calc(var(--bar-width) / 2); }
.series-track-signed .series-bar.negative { inset-inline: auto 50%; background: var(--muted); }
.series-track .series-bar.zero { width: 2px; }
@media (max-width: 600px) {
  .series-summary { grid-template-columns: minmax(0, 1fr); }
}
</style>
