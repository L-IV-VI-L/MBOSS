<script setup lang="ts">
/** 按确认月结展示人工成本。服务端按整月可见范围计算合计。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { formatDecimal } from '../../shared/decimal'
import type { Page } from '../../shared/types'
import { errorMessage, request } from '../api'
import { session } from '../session'

const labels = {
  selected_income_amount: '月结收入（元）',
  labor_cost: '人工成本（元）',
  labor_percent: '人工成本占比',
} as const
type Figures = Partial<Record<keyof typeof labels, string | null>>
type Row = Figures & { id: number; project_name?: string; revision_no?: number; requires_source_review?: boolean }
type Report = Page<Row> & { period_month: string; totals: Figures }

const month = ref('')
const report = ref<Report>()
const page = ref(1)
const busy = ref(false)
const error = ref('')
const pageSize = 20
let generation = 0

const columns = computed(() => {
  const fields = { project_name: '项目', ...labels, requires_source_review: '来源状态', id: '月结依据' }
  return Object.entries(fields)
    .filter(([key]) => report.value?.results.some(row => Object.hasOwn(row, key)))
    .map(([key, title]) => ({
      key, title, dataIndex: key, align: key in labels ? 'right' as const : 'left' as const,
    }))
})
const canOpen = computed(() => session.menus.some(menu => menu.code === 'pm.month_result.menu.manage'))

function display(key: string, value: string | null | undefined) {
  if (value === undefined) return '—'
  if (value === null) return key === 'labor_percent' ? '无法计算' : '待核对'
  if (value === '***' || !(key in labels)) return value
  return formatDecimal(value) + (key === 'labor_percent' ? '%' : '')
}

async function load(number = 1) {
  const token = ++generation
  report.value = undefined
  error.value = ''
  busy.value = true
  const query = new URLSearchParams({ page: String(number), page_size: String(pageSize) })
  if (month.value) query.set('period_month', month.value)
  try {
    const result = await request<Report>('/api/finance/project-labor/?' + query)
    if (token !== generation) return
    report.value = result
    month.value = result.period_month
    page.value = number
  } catch (cause) {
    if (token === generation) error.value = errorMessage(cause)
  } finally {
    if (token === generation) busy.value = false
  }
}
function refresh() {
  void load(page.value)
}
onMounted(() => {
  void load()
  window.addEventListener('focus', refresh)
})
onBeforeUnmount(() => {
  ++generation
  window.removeEventListener('focus', refresh)
})
</script>

<template>
  <header class="page-heading"><h1>项目人工成本报表</h1></header>
  <section class="data-panel labor-report">
    <label>业务月份 <input v-model="month" type="month" @change="load(1)" /></label>
    <p class="hint">按已确认月结统计各项目采用的人工成本。占比按同一范围的人工成本除以月结收入计算。</p>
    <p v-if="busy" role="status">正在核对项目月结…</p>
    <a-alert v-if="error" role="alert" type="error" :message="error">
      <template #action><a-button @click="load()">重新查询</a-button></template>
    </a-alert>
    <template v-if="report?.count">
      <h2>本月合计 <small>{{ report.count }} 个已月结项目</small></h2>
      <dl class="figures">
        <template v-for="(label, key) in labels" :key="key">
          <div v-if="Object.hasOwn(report.totals, key)" :data-figure="key">
            <dt>{{ label }}</dt>
            <dd>{{ display(key, report.totals[key]) }}</dd>
          </div>
        </template>
      </dl>
      <a-table v-table-scroll="'项目人工成本明细'" size="small" :columns="columns" :data-source="report.results"
        :pagination="false" row-key="id" :scroll="{ x: 'max-content' }">
        <template #bodyCell="{ column, record, text }">
          <template v-if="column.key === 'id'">
            <router-link v-if="canOpen" :to="{ path: '/pm/month-results', query: { view_month_result: record.id } }">
              查看月结原单
            </router-link>
            <span v-else>月结原单</span>
            <span v-if="record.revision_no"> · 第 {{ record.revision_no }} 版</span>
          </template>
          <template v-else-if="column.key === 'requires_source_review'">
            {{ text == null ? '—' : text ? '待复核' : '已核对' }}
          </template>
          <template v-else>{{ display(column.key, text) }}</template>
        </template>
      </a-table>
      <a-pagination v-if="report.count > pageSize" :current="page" :total="report.count" :page-size="pageSize"
        :show-size-changer="false" @change="load" />
    </template>
    <p v-else-if="report" role="status">当月没有可查看的已确认项目月结。</p>
  </section>
</template>

<style scoped>
.labor-report { padding: 16px; min-width: 0 }
.labor-report label { display: flex; align-items: center; gap: 8px }
.labor-report input { min-height: 36px; font: inherit }
.hint, .figures dt, small { color: var(--muted) }
.labor-report h2 { font-size: 18px }
small { font-size: 14px; font-weight: 400 }
.figures { display: flex; flex-wrap: wrap; gap: 12px 28px }
.figures dd { margin: 2px 0 0; font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums }
</style>
