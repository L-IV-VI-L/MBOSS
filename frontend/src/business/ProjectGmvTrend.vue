<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 查询指定品牌的连续月份，缺失和待复核月份保留在图表中。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import ProjectGmvChart from './ProjectGmvChart.vue'
import ProjectGmvSource, { type GmvSelection } from './ProjectGmvSource.vue'
import { gmvStatus, type GmvValue } from './project-gmv'

interface TrendRow extends GmvValue { period_month: string; project_name: string | null; department_name: string | null }
interface Trend { project_id: number; project_name: string; items: TrendRow[] }
const props = defineProps<{ defaultMonth: string; defaultProject?: number; projects: { value: number; label: string }[] }>()
const project = ref(props.defaultProject)
const start = ref(props.defaultMonth)
const end = ref(props.defaultMonth)
const applied = ref('')
const report = ref<Trend>()
const failure = ref('')
const loading = ref(false)
const source = ref<GmvSelection>()
let generation = 0
const query = computed(() => project.value && start.value && end.value ? new URLSearchParams({
  project_id: String(project.value), start_month: start.value + '-01', end_month: end.value + '-01',
}).toString() : '')
const active = computed(() => query.value === applied.value ? report.value : undefined)
const bars = computed(() => active.value?.items.map(row => ({ ...row, key: row.period_month, label: row.period_month.slice(0, 7) })) ?? [])
const columns = [
  { key: 'month', title: '业务月', width: 110 }, { key: 'department', dataIndex: 'department_name', title: '当月归属部门', width: 170 },
  { key: 'gmv', title: 'GMV（元）', width: 165, align: 'right' as const },
  { key: 'status', title: '状态', width: 140 }, { key: 'source', title: '月报来源', width: 135 },
]

watch(query, () => { ++generation; loading.value = false; failure.value = '' })
watch(() => props.defaultMonth, month => {
  if (!start.value) start.value = month
  if (!end.value) end.value = month
})

async function load() {
  const scope = query.value
  if (!scope || loading.value) return
  failure.value = ''
  const [sy, sm] = start.value.split('-').map(Number)
  const [ey, em] = end.value.split('-').map(Number)
  const span = (ey! - sy!) * 12 + em! - sm!
  if (span < 0 || span >= 12) {
    failure.value = '起止月份须顺序填写，最多查询连续 12 个月。'
    return
  }
  const token = ++generation
  loading.value = true
  try {
    const result = await request<Trend>(`/api/preview/project-overview/gmv-trend/?${scope}`)
    if (token === generation) { report.value = result; applied.value = scope }
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally { if (token === generation) loading.value = false }
}

function openSource(row: TrendRow) {
  if (!active.value || !row.gmv_source) return
  source.value = { ...row, projectId: active.value.project_id,
    label: `${row.project_name ?? active.value.project_name} · ${row.period_month.slice(0, 7)}` }
}
</script>

<template>
  <a-alert v-if="failure" class="business-alert" type="error" show-icon role="alert" :message="failure" />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="load">
    <a-form-item label="趋势品牌" html-for="trend-project">
      <a-select id="trend-project" v-model:value="project" aria-label="趋势品牌" show-search option-filter-prop="label"
        :options="projects" placeholder="选择品牌项目" />
    </a-form-item>
    <a-form-item label="起始月" html-for="trend-start"><a-input id="trend-start" v-model:value="start" type="month" /></a-form-item>
    <a-form-item label="结束月" html-for="trend-end"><a-input id="trend-end" v-model:value="end" type="month" /></a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!query" :loading="loading">查询 GMV 趋势</a-button>
  </a-form>
  <template v-if="active && !loading">
    <p class="muted" role="status">{{ active.project_name }} · {{ active.items.length }} 个业务月</p>
    <ProjectGmvChart title="品牌月度 GMV 趋势" :items="bars" />
    <section class="business-panel business-table" aria-label="月度 GMV 趋势明细">
      <a-table row-key="period_month" :columns="columns" :data-source="active.items" :pagination="false" :scroll="{ x: 720 }">
        <template #bodyCell="{ column, record }">
          <span v-if="column.key === 'month'">{{ record.period_month.slice(0, 7) }}</span>
          <span v-else-if="column.key === 'gmv'">{{ formatDecimal(record.gmv) }}</span>
          <span v-else-if="column.key === 'status'">{{ gmvStatus[record.gmv_status as GmvValue['gmv_status']] }}</span>
          <a-button v-else-if="column.key === 'source' && record.gmv_source" type="link" size="small"
            @click="openSource(record)">查看 GMV 来源</a-button>
        </template>
      </a-table>
    </section>
  </template>
  <ProjectGmvSource :selection="source" @close="source = undefined" />
</template>
