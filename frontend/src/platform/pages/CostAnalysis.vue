<script setup lang="ts">
import { useLatestQuery } from '../search'
/** 普通财务按部门、项目和期间查看月报采用的成本，打开当时版本的来源。 */
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, errorMessage, readQuery, request } from '../api'
import { businessResources } from '../businessResources'
import { costLabels, projectBuckets, statusLabels, type CostReport, type CostSource, type SourceSelection } from '../costAnalysis'
import { money } from '../financeAnalysis'
import FinanceTrend from '../FinanceTrend.vue'
import { session } from '../session'
import { narrowed, onVisibleRefresh, temporaryFailure, updatedTime } from '../refresh'

const route = useRoute(), router = useRouter()
const currentMonth = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit'}).format(new Date())
const [year, month] = currentMonth.split('-').map(Number)
// 月报在次月生成。从上一个完整月份开始，避免默认进入仍未出表的当月。
const previousMonth = new Date(Date.UTC(year, month - 2, 1)).toISOString().slice(0, 7)
const defaults = {start_month:previousMonth, end_month:previousMonth, department_id:'', project_name:''}
const queryValue = (key:string) => typeof route.query[key] === 'string' ? String(route.query[key]) : ''
const restoredStart = queryValue('start_month') || previousMonth
const saved = {
  start_month:restoredStart, end_month:queryValue('end_month') || restoredStart,
  department_id:queryValue('department_id'), project_name:queryValue('project_name'),
}
const filters = reactive({...saved}), applied = ref({...saved})
const projectPage = ref(Math.max(1, parseInt(queryValue('page')) || 1))
const pageSizes = [10, 20, 50, 100], savedSize = Number(queryValue('page_size'))
const projectSize = ref(pageSizes.includes(savedSize) ? savedSize : 10)
const report = ref<CostReport>(), departments = ref<CostReport['departments']>([])
const busy = ref(false), error = ref(''), forbidden = ref(false), invalid = ref('')
const selection = ref<SourceSelection>(), sources = ref<{count:number; results:CostSource[]}>()
const sourcePage = ref(1), sourceSize = ref(10), sourceBusy = ref(false), sourceError = ref('')
const updated = ref(''), warning = ref(''), refreshing = ref(false)
const sourceUpdate = ref<{count:number; results:CostSource[]}>()
let sourceVersions = ''
const api = '/api/finance/analytics/costs/'
let reportRequest = 0, sourceRequest = 0
const publishedMonths = computed(() => report.value?.trend.filter(row => row.revision != null).length ?? 0)
const hasPublished = computed(() => publishedMonths.value > 0)
const hasCosts = computed(() => report.value && (report.value.count > 0 || (report.value.company_visible && hasPublished.value)))
const cards = computed(() => (['total', ...projectBuckets] as const).filter(key => Object.hasOwn(report.value?.totals ?? {}, key)))
const visibleBuckets = computed(() => projectBuckets.filter(key => Object.hasOwn(report.value?.totals ?? {}, key)))
const trend = computed(() => report.value?.trend.map(row => ({...row, period_month:row.month})) ?? [])
const readable = (value:string | null | undefined) => value != null && value !== '***'
const display = (value:string | null | undefined) => value === undefined ? '—' : money(value)
const canOpenMonthlyReport = computed(() => session.menus.some(menu => menu.code === 'finance.company_report.menu.list'))

function query() {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(applied.value)) if (value) params.set(key, value)
  return params
}
function closeSources() {
  ++sourceRequest
  selection.value = undefined
  sources.value = undefined
  sourceUpdate.value = undefined
  sourceError.value = ''
  sourceBusy.value = false
}
const reportQuery = useLatestQuery()
async function load(syncRoute = true, quiet = false) {
  const ticket = ++reportRequest
  if (!quiet) { closeSources(); report.value = undefined; updated.value = '' }
  refreshing.value = quiet
  busy.value = !report.value
  error.value = ''
  warning.value = ''
  forbidden.value = false
  const params = query()
  params.set('page', String(projectPage.value))
  params.set('page_size', String(projectSize.value))
  try {
    if (syncRoute) await router.replace({path:route.path, query:Object.fromEntries(params)})
    if (ticket !== reportRequest) return
    const result = await readQuery<CostReport>(api + '?' + params, reportQuery.begin())
    if (ticket !== reportRequest) return
    report.value = result
    departments.value = result.departments
    updated.value = updatedTime()
  } catch (cause) {
    if (ticket !== reportRequest) return
    if (quiet && report.value && temporaryFailure(cause)) {
      warning.value = '更新失败，当前显示上次读取的数据。'
      return
    }
    closeSources()
    report.value = undefined
    updated.value = ''
    error.value = errorMessage(cause)
    forbidden.value = cause instanceof ApiError && cause.status === 403
    departments.value = []
  } finally {
    if (ticket === reportRequest) { busy.value = false; refreshing.value = false }
  }
}
function search() {
  const ordinal = (value:string) => {
    const [y, m] = value.split('-').map(Number)
    return y * 12 + m
  }
  const count = ordinal(filters.end_month) - ordinal(filters.start_month) + 1
  invalid.value = !Number.isInteger(count) || count < 1 || count > 24 ? '结束月份须在开始月份之后或同月，最多查询连续 24 个月。' : ''
  if (invalid.value) return
  applied.value = {...filters, project_name:filters.project_name.trim()}
  projectPage.value = 1
  void load()
}
function reset() { Object.assign(filters, defaults); search() }
function pageChanged(number:number, size:number) {
  projectPage.value = size === projectSize.value ? number : 1
  projectSize.value = size
  void load()
}
async function openSources(chosen:SourceSelection, number = 1, size = 10, quiet = false) {
  if (!report.value) return
  const ticket = ++sourceRequest
  if (!selection.value || selection.value !== chosen) {
    sourceVersions = report.value.trend.map(row => row.month + ':' + (row.revision ?? 0)).join(',')
  }
  selection.value = chosen
  if (!quiet) { sources.value = undefined; sourceUpdate.value = undefined }
  sourceBusy.value = !sources.value
  sourceError.value = ''
  sourcePage.value = number
  sourceSize.value = size
  const params = query()
  for (const [key, value] of Object.entries(chosen)) if (key !== 'title') params.set(key, String(value))
  // 参与本次对账的每月版本固定下来，翻页期间重出月报也能追到原版。
  if (!chosen.month) params.set('versions', sourceVersions)
  params.set('page', String(number))
  params.set('page_size', String(size))
  try {
    const result = await request<{count:number; results:CostSource[]}>(api + 'sources/?' + params)
    if (ticket !== sourceRequest) return
    if (!quiet || !sources.value || narrowed(sources.value, result)) {
      sources.value = result
      sourceUpdate.value = undefined
    } else sourceUpdate.value = JSON.stringify(result) === JSON.stringify(sources.value) ? undefined : result
  } catch (cause) {
    if (ticket === sourceRequest) {
      if (!temporaryFailure(cause)) { sources.value = undefined; sourceUpdate.value = undefined }
      sourceError.value = errorMessage(cause)
    }
  } finally {
    if (ticket === sourceRequest) sourceBusy.value = false
  }
}
function sourcePageChanged(number:number, size:number) {
  if (selection.value) void openSources(selection.value, size === sourceSize.value ? number : 1, size)
}
function original(row:CostSource) {
  if (!row.link) return
  const resource = businessResources.find(item => item.path === row.link!.path)
  if (resource && session.menus.some(menu => menu.code === resource.menu)) return row.link
}
function recheckScope() {
  if (busy.value || refreshing.value) return
  if (selection.value) void openSources(selection.value, sourcePage.value, sourceSize.value, true)
  void load(false, true)
}
onVisibleRefresh(recheckScope)
onMounted(() => { void load() })
onBeforeUnmount(() => { ++reportRequest; ++sourceRequest })
</script>

<template>
  <section class="analysis cost-analysis" aria-label="成本分析看板">
    <header class="page-heading"><h1>成本分析看板</h1><a-space><small v-if="updated">上次更新 {{updated}}</small><a-button :loading="refreshing" @click="recheckScope">刷新</a-button></a-space></header>
    <form class="data-panel filters" @submit.prevent="search">
      <label>开始月份<input v-model="filters.start_month" type="month" required :aria-invalid="!!invalid"></label>
      <label>结束月份<input v-model="filters.end_month" type="month" required :aria-invalid="!!invalid"></label>
      <label>项目部门<select v-model="filters.department_id"><option value="">全部授权部门</option>
        <option v-for="dept in departments" :key="dept.id" :value="String(dept.id)">{{dept.name}}</option></select></label>
      <label>项目名称<input v-model.trim="filters.project_name" type="search" maxlength="128" placeholder="输入项目名称"></label>
      <div class="filter-actions"><a-button @click="reset" :disabled="busy">重置</a-button><a-button class="query-action" type="primary" html-type="submit" :loading="busy">查询</a-button></div>
      <p v-if="invalid" role="alert">{{invalid}}</p>
    </form>

    <p v-if="warning" role="status">{{warning}}</p>
    <div v-if="busy" class="data-panel loading" role="status"><span>正在读取月报成本…</span><i v-for="n in 5" :key="n"></i></div>
    <div v-else-if="error" class="data-panel state" role="alert"><h2>{{forbidden ? '无权查看成本分析' : '成本分析加载失败'}}</h2>
      <p>{{forbidden ? '请联系管理员核对项目人工成本报表权限。' : error}}</p><a-button @click="load()">重试</a-button></div>
    <template v-else-if="report">
      <p class="query-status" role="status">{{report.start_month}} 至 {{report.end_month}} · 共 {{report.count}} 个项目 · {{report.company_visible ? '含公司承担及待归属' : '当前项目范围'}}
        <span v-if="hasPublished && publishedMonths < report.trend.length"> · 已出表 {{publishedMonths}}/{{report.trend.length}} 个月，汇总仅含已出表金额</span></p>
      <div v-if="!hasPublished" class="data-panel state"><h2>所选期间尚无可用月报</h2><p>请调整月份，或请财务核对经营月报是否已出表。</p></div>
      <div v-else-if="!hasCosts" class="data-panel state"><h2>当前条件下没有可查看的项目成本</h2><p>请调整项目名称、部门或月份。</p><a-button @click="reset">清空筛选</a-button></div>
      <template v-else>
        <div class="cards">
          <div v-for="key in cards" :key="key" class="data-panel kpi" :data-metric="key">
            <span>{{costLabels[key]}}（元）</span><strong>{{display(report.totals[key])}}</strong>
            <button v-if="key !== 'total' && readable(report.totals[key])" class="text-action" @click="openSources({title:costLabels[key],bucket:key})">查看来源</button>
          </div>
        </div>
        <div class="charts">
          <FinanceTrend class="data-panel chart-panel" title="逐月项目成本" :metrics="visibleBuckets" :rows="trend"/>
          <section class="data-panel ledger items" aria-label="成本科目构成"><header><h2>成本科目构成</h2><span>元</span></header>
            <p v-if="!report.items.length">当前范围没有可展示的成本科目。</p>
            <ul v-else><li v-for="item in report.items" :key="item.code">
              <button class="text-action" @click="openSources({title:item.label, item:item.code})">{{item.label}}</button>
              <span class="number">{{display(item.amount)}}</span>
            </li></ul>
          </section>
        </div>
        <section v-if="report.company_visible" class="data-panel ledger" aria-label="公司承担与待归属">
          <header><h2>公司承担与待归属</h2><span>元</span></header>
          <div class="company-amounts">
            <div v-for="key in (['company','pending'] as const)" :key="key" :data-metric="key">
              <span>{{costLabels[key]}}</span><strong class="number">{{display(report.totals[key])}}</strong>
              <button v-if="readable(report.totals[key]) || (key === 'pending' && report.totals.pending_complete === false)"
                class="text-action" @click="openSources({title:costLabels[key],bucket:key})">查看来源</button>
            </div>
          </div>
          <p class="explain">公司承担含公司或部门承担的费用及人工。待归属金额另列，财务确认归属后再计入成本。</p>
          <p v-if="report.totals.pending_complete === false" class="explain" role="status">待归属另有金额待核，可查看来源确认原因。</p>
        </section>
        <section class="data-panel ledger" aria-label="项目成本明细"><header><h2>项目成本明细</h2><span>元</span></header>
          <div class="table-scroll" tabindex="0" aria-label="项目成本明细表，可横向滚动"><table>
            <thead><tr><th>项目</th><th v-for="key in visibleBuckets" :key="key" class="number">{{costLabels[key]}}</th><th class="number">项目成本合计</th><th class="actions">操作</th></tr></thead>
            <tbody><tr v-for="row in report.results" :key="row.project_id"><td :title="row.project_name">{{row.project_name}}</td>
              <td v-for="key in visibleBuckets" :key="key" class="number">{{display(row[key])}}</td><td class="number">{{display(row.total)}}</td>
              <td class="actions"><a-button type="link" @click="openSources({title:row.project_name, project_id:row.project_id})">查看来源</a-button></td>
            </tr></tbody>
          </table></div>
          <p v-if="!report.results.length">所选范围只有公司层面的成本记录。</p>
          <a-pagination v-if="report.count" class="pager" :current="projectPage" :page-size="projectSize" :total="report.count"
            show-size-changer show-quick-jumper :page-size-options="pageSizes.map(String)" @change="pageChanged"/>
        </section>
      </template>
      <section v-if="hasPublished" class="data-panel ledger" aria-label="经营月报核对"><header><h2>经营月报核对</h2><span>元</span></header>
        <p class="explain">逐月核对所选范围采用的成本及月报版本。尚未出表的月份保留为待核。</p>
        <div class="table-scroll" tabindex="0"><table><thead><tr><th>月份</th><th>月报状态</th><th class="number">已核对成本</th><th class="number">同范围月报成本</th><th class="number">核对差额</th><th>采用版本</th></tr></thead>
          <tbody><tr v-for="row in report.trend" :key="row.month"><td>{{row.month}}</td><td>{{statusLabels[row.status]}}</td>
            <td class="number">{{display(row.total)}}</td><td class="number">{{display(row.benchmark)}}</td><td class="number">{{display(row.difference)}}</td>
            <td><router-link v-if="row.revision && report.company_visible && canOpenMonthlyReport"
                :to="{path:'/finance/company-reports',query:{period_month:row.month,revision:row.revision}}">第 {{row.revision}} 版月报</router-link>
              <button v-else-if="row.revision" class="text-action" @click="openSources({title:row.month+' 月报来源',month:row.month,revision:row.revision})">第 {{row.revision}} 版来源</button>
              <span v-else>—</span></td></tr></tbody>
        </table></div>
      </section>
    </template>
    <a-drawer :open="!!selection" :width="'min(560px,100vw)'" :title="selection?.title + ' · 成本来源'" @close="closeSources">
      <p v-if="sourceBusy" role="status">正在读取采用的凭据…</p>
      <div v-else-if="sourceError" role="alert"><p>{{sourceError}}</p><a-button @click="sourcePageChanged(sourcePage, sourceSize)">重试</a-button></div>
      <p v-if="sourceUpdate" role="status">凭据有更新 <a-button type="link" @click="sources=sourceUpdate; sourceUpdate=undefined">查看新版</a-button></p>
      <div v-if="sources" class="documents">
        <p v-if="!sources.count">当前范围没有可查看的来源行。</p>
        <template v-else><p>{{applied.start_month}} 至 {{applied.end_month}} · 共 {{sources.count}} 条来源</p>
          <ul><li v-for="(row,index) in sources.results" :key="index">
            <div><strong>{{costLabels[row.bucket]}}</strong><span>{{row.month}} · 月报第 {{row.revision}} 版</span></div>
            <div><router-link v-if="original(row)" :to="original(row)!">{{row.label}}</router-link><span v-else>{{row.label}}</span>
              <span class="number">{{row.amount == null ? '金额待核' : display(row.amount) + ' 元'}}</span></div>
            <small v-if="row.project_name || row.source_revision">{{row.project_name}}<template v-if="row.project_name && row.source_revision"> · </template><template v-if="row.source_revision">来源第 {{row.source_revision}} 版</template></small>
          </li></ul>
          <a-pagination class="pager" size="small" :current="sourcePage" :page-size="sourceSize" :total="sources.count"
            show-size-changer :page-size-options="pageSizes.map(String)" @change="sourcePageChanged"/>
        </template>
      </div>
    </a-drawer>
  </section>
</template>
<style scoped src="./finance-analysis.css"></style>
<style scoped>
.items {align-content:start}
.items ul {list-style:none;margin:0;padding:0;max-height:20rem;overflow:auto}
.items li,.company-amounts>div {display:flex;align-items:baseline;gap:var(--space-3);padding:var(--space-2) 0}
.items li {justify-content:space-between;border-bottom:1px solid var(--el-table-border-color)}
.company-amounts {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr));gap:var(--space-4)}
.company-amounts .number {margin-inline-start:auto;font-weight:var(--fw-medium)}
.text-action {background:transparent;border:0;padding:0;font:inherit;color:var(--primary);text-align:left;cursor:pointer}
.text-action:hover {text-decoration:underline}
.kpi .text-action {display:block;margin:var(--space-2) 0 0 auto;font-size:var(--el-font-size-small)}
.documents small {color:var(--muted)}
</style>
