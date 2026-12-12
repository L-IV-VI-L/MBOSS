<script setup lang="ts">
import { formatDecimal } from '../../shared/decimal'
/** 汇总、原单都按当前筛选和授权重新读取；过期的请求不能重新显示旧金额。 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { TableColumnsType } from 'ant-design-vue'
import type { Page } from '../../shared/types'
import { errorMessage, request } from '../api'
import { onVisibleRefresh, temporaryFailure, updatedTime, visibleSnapshot } from '../refresh'
import { display } from '../businessResources'
import BoardProgress from '../BoardProgress.vue'

type FilterField = 'department_name' | 'project_name' | 'project_status'
type Row = { id: number; period_month: string; project_id: number; project_name?: string | null
  department_name?: string | null; project_status?: string | null; settlement_no?: string; recognized_income?: string | null }
type Summary = { total: string | null; monthly_average: string | null; month_count: number; issue_count: number; source_count: number }
type Report = Page<Row> & { filter_fields: FilterField[]; summary?: Summary }

function currentMonth() {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date()).slice(0, 7)
}
const month = currentMonth()
const draft = ref({ period_month: month, end_month: month, department_name: '', project_name: '', project_status: '' })
const applied = ref({ ...draft.value })
// 首末月都计入 24 个月的查询上限，与两套月收入台账共用口径。
const latestEnd = computed(() => {
  const [year, start] = draft.value.period_month.split('-').map(Number)
  if (!year || !start) return undefined
  const end = new Date(Date.UTC(year, start - 1 + 23, 1))
  return end.toISOString().slice(0, 7)
})
const report = ref<Report>(), fields = ref<FilterField[]>([]), page = ref(1)
const loading = ref(false), error = ref('')
const drawer = ref(false), detail = ref<Record<string, unknown>>(), detailError = ref('')
const revision = ref<Record<string, unknown>>(), updated = ref(''), warning = ref(''), refreshing = ref(false)
const progress = ref<InstanceType<typeof BoardProgress>>()
let openedId: number | undefined
let sequence = 0, detailSequence = 0

const labels = { project_name: '项目', recognized_income: '最终结款收入（元）', period_month: '实际结款月',
  department_name: '结算归属部门', project_status: '项目状态', settlement_no: '结算单号' }
const sourceLabels = { settlement_no: '结算单号', business_period_month: '业务归属月', settlement_period_month: '结算办理月',
  recognized_income_amount: '确认收入（元）', settlement_amount: '实际结款（元）', settled_at: '结算时间',
  source_reference: '来源依据', revision_no: '结算版本', status_code: '单据状态' }
const columns = computed<TableColumnsType<Row>>(() => [
  ...Object.entries(labels)
    .filter(([key]) => key === 'project_name' || report.value?.results.some(row => Object.hasOwn(row, key)))
    .map(([key, title]) => ({ key, title, dataIndex: key, align: key === 'recognized_income' ? 'right' as const : 'left' as const })),
  { key: 'action', title: '依据', align: 'right', fixed: 'right', width: 96 },
])

function money(value: unknown) {
  return formatDecimal(value, { grouping: true, empty: '待核对' })
}
function closeSource() {
  ++detailSequence
  openedId = undefined
  revision.value = undefined
  drawer.value = false
  detail.value = undefined
  detailError.value = ''
}
async function openSource(id: number, quiet = false) {
  if (!quiet) closeSource()
  openedId = id
  const token = ++detailSequence
  drawer.value = true
  try {
    const result = await request<Record<string, unknown>>('/api/finance/income/' + id + '/')
    if (token !== detailSequence) return
    detailError.value = ''
    if (!quiet || !detail.value) {
      detail.value = result
      revision.value = undefined
    } else {
      detail.value = visibleSnapshot(detail.value,result)
      revision.value = JSON.stringify(detail.value) === JSON.stringify(result) ? undefined : result
    }
  } catch (cause) {
    if (token !== detailSequence) return
    if (!temporaryFailure(cause)) { detail.value = undefined; revision.value = undefined }
    detailError.value = errorMessage(cause)
  }
}
async function load(number = 1, quiet = false) {
  const token = ++sequence
  if (!quiet) {
    closeSource()
    report.value = undefined
    updated.value = ''
  }
  warning.value = ''
  error.value = ''
  refreshing.value = quiet
  loading.value = !quiet || !report.value
  const query = new URLSearchParams({ page: String(number), page_size: '20' })
  for (const [key, value] of Object.entries(applied.value)) if (value) query.set(key, value)
  try {
    const result = await request<Report>('/api/pm/revenue-board/?' + query)
    if (token === sequence) {
      report.value = result
      fields.value = result.filter_fields
      page.value = number
      updated.value = updatedTime()
    }
  } catch (cause) {
    if (token !== sequence) return
    if (quiet && report.value && temporaryFailure(cause)) warning.value = '更新失败，当前显示上次读取的数据。'
    else {
      report.value = undefined
      fields.value = []
      updated.value = ''
      closeSource()
      error.value = errorMessage(cause)
    }
  } finally { if (token === sequence) { loading.value = false; refreshing.value = false } }
}
function submit() {
  applied.value = { ...draft.value }
  load()
}
function reset() {
  Object.assign(draft.value, { department_name: '', project_name: '', project_status: '' })
  submit()
}
function refresh() {
  if (loading.value || refreshing.value) return
  if (openedId !== undefined) void openSource(openedId, true)
  void progress.value?.recheck()
  void load(page.value, true)
}
onVisibleRefresh(refresh)
onMounted(() => { void load() })
onBeforeUnmount(() => { ++sequence; ++detailSequence })
</script>

<template>
  <section aria-labelledby="board-title" class="board">
    <div class="page-heading"><h1 id="board-title">项目收入看板</h1><a-space><small v-if="updated">上次更新 {{ updated }}</small><a-button :loading="refreshing" @click="refresh">刷新</a-button></a-space></div>
    <form aria-label="项目收入筛选" @submit.prevent="submit">
      <label>起始结款月<input v-model="draft.period_month" type="month" required /></label>
      <label>结束结款月<input v-model="draft.end_month" type="month" :min="draft.period_month" :max="latestEnd" required /></label>
      <label v-if="fields.includes('department_name')">结算归属部门<input v-model.trim="draft.department_name" maxlength="64" /></label>
      <label v-if="fields.includes('project_name')">项目名称<input v-model.trim="draft.project_name" maxlength="128" /></label>
      <label v-if="fields.includes('project_status')">项目状态<select v-model="draft.project_status">
        <option value="">全部状态</option><option value="ONGOING">存续</option><option value="ENDED">已结束</option>
      </select></label>
      <div class="buttons"><a-button class="query-action" type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button></div>
    </form>
    <a-alert v-if="warning" type="warning" :message="warning" role="status" show-icon />
    <a-alert v-if="error" type="error" :message="error" role="alert" show-icon />
    <p v-else-if="loading" role="status">正在读取已确认结算…</p>
    <template v-else-if="report">
      <BoardProgress ref="progress" kind="income" :filters="applied" />
      <template v-if="report.summary && report.summary.source_count">
        <dl class="metrics">
          <div><dt>总收入（元）</dt><dd>{{ money(report.summary.total) }}</dd></div>
          <div><dt>月均收入（元）</dt><dd>{{ money(report.summary.monthly_average) }}</dd></div>
        </dl>
        <p class="basis">按实际结款日期汇总最终结款金额，月均按所选 {{ report.summary.month_count }} 个自然月计算。</p>
        <a-alert v-if="report.summary.issue_count" type="warning" show-icon :message="'有 ' + report.summary.issue_count + ' 条结算缺少最终结款金额或单号重复，请核对原单。'" />
      </template>
      <p v-if="!report.count" role="status">所选期间和条件下没有可查看的已确认结算。</p>
      <template v-else>
        <h2>结算明细 <small>共 {{ report.count }} 条</small></h2>
        <a-table v-table-scroll="'项目收入结算明细'" :columns="columns" :data-source="report.results" :pagination="false"
          row-key="id" :scroll="{x:'max-content'}">
          <template #bodyCell="{ column, record, text }">
            <a-button v-if="column.key === 'action'" type="link" @click="openSource(record.id)">查看结算</a-button>
            <span v-else-if="column.key === 'project_name'">{{ text || (record.project_id ? '项目编号 ' + record.project_id : '—') }}</span>
            <span v-else-if="column.key === 'project_status'">{{ text === 'ONGOING' ? '存续' : display('status_code', text) }}</span>
            <span v-else-if="column.key === 'recognized_income'">{{ text === undefined ? '—' : money(text) }}</span>
            <span v-else>{{ display(column.key, text) }}</span>
          </template>
        </a-table>
        <a-pagination v-if="report.count > 20" :current="page" :total="report.count" :page-size="20" :show-size-changer="false" @change="(number: number) => load(number)" />
      </template>
    </template>
    <a-drawer :open="drawer" title="结算原单" width="min(440px, 100vw)" @close="closeSource">
      <a-alert v-if="detailError" role="alert" type="error" :message="detailError" show-icon />
      <p v-if="revision" role="status">单据有更新 <a-button type="link" @click="detail=revision; revision=undefined">查看新版</a-button></p>
      <dl v-if="detail" class="source">
        <template v-for="(name, key) in sourceLabels" :key="key">
          <div v-if="Object.hasOwn(detail, key)"><dt>{{ name }}</dt>
            <dd>{{ key.endsWith('_amount') ? money(detail[key]) : display(key, detail[key]) }}</dd></div>
        </template>
      </dl>
      <p v-else-if="!detailError" role="status">正在读取结算原单…</p>
    </a-drawer>
  </section>
</template>

<style scoped>
.board{min-width:0}
form,.metrics{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:16px}
form,.buttons{display:flex;align-items:end;flex-wrap:wrap;gap:12px}
form{margin-bottom:16px}label{display:grid;gap:4px;min-width:0}
input,select{width:10rem;max-width:100%;min-height:36px;padding:5px 8px;border:1px solid #a6b2c3;border-radius:6px;font:inherit;color:inherit;background:var(--surface)}
.metrics{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem;margin:0}
dt,.basis,small{color:var(--muted)}dd{margin:0;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.metrics dd{font-size:1.5rem;font-weight:650}.basis{margin:6px 0 16px}
h2{font-size:1.1rem;margin:18px 0 8px}small{font-weight:400;font-size:.85rem}
.source div{display:grid;grid-template-columns:8rem 1fr;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}
.ant-pagination{margin-top:12px}.board :deep(td){font-variant-numeric:tabular-nums}
.board :deep(td .ant-btn-link){padding-inline:0}
@media(max-width:640px){label{flex:1 1 9rem}input,select{width:100%}.metrics{padding:12px}.metrics dd{font-size:1.2rem}}
</style>
