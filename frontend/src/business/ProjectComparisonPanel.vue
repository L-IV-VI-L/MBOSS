<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 同月并排核对品牌项目已确认的 GSV、目标和来源版本。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface ProjectOption { id: number; name: string; project_code: string }
type ProgressIssue = 'OUTSIDE_PERIOD' | 'MISSING_CONFIRMED_VALUES' | 'ZERO_TARGET'
interface ComparisonRow {
  id: number; project_name: string; project_code: string; department_name: string | null
  gsv: string | null; gsv_target: string | null; gsv_progress: string | null
  metric_revision: number | null; target_revision: number | null; progress_issue: ProgressIssue | null
}
interface Comparison { items: ComparisonRow[]; period_month: string }

const props = defineProps<{ defaultMonth: string; projects: ProjectOption[]; projectsLoading: boolean; projectsError: string }>()
const emit = defineEmits<{ retryProjects: [] }>()
const month = ref(props.defaultMonth)
const selectedProjects = ref<number[]>([])
const result = ref<Comparison>()
const error = ref('')
const loading = ref(false)
let queryVersion = 0

const projectOptions = computed(() => props.projects.map(item => ({ value: item.id, label: `${item.name} · ${item.project_code}` })))
const canLoad = computed(() => !!month.value && selectedProjects.value.length >= 2)
const issueLabels: Record<ProgressIssue, string> = {
  OUTSIDE_PERIOD: '当月无有效经营期间', MISSING_CONFIRMED_VALUES: '数据或目标待确认', ZERO_TARGET: '目标为零',
}
const columns = [
  { key: 'project', title: '品牌项目', width: 240 },
  { key: 'gsv', title: '确认 GSV（元）', width: 165, align: 'right' as const },
  { key: 'gsv_target', title: '确认 GSV 目标（元）', width: 175, align: 'right' as const },
  { key: 'progress', title: 'GSV 目标完成率', width: 170, align: 'right' as const },
]

watch(() => props.defaultMonth, value => { if (!month.value) month.value = value })
watch([month, selectedProjects], () => {
  ++queryVersion
  result.value = undefined
  error.value = ''
  loading.value = false
})

async function load() {
  if (!canLoad.value || loading.value) return
  const token = ++queryVersion
  const query = new URLSearchParams({ period_month: `${month.value}-01`, project_ids: selectedProjects.value.join(',') })
  loading.value = true
  error.value = ''
  result.value = undefined
  try {
    const data = await request<Comparison>(`/api/preview/project-overview/comparison/?${query}`)
    if (token === queryVersion) result.value = data
  } catch (failure) {
    if (token === queryVersion) error.value = errorMessage(failure)
  } finally {
    if (token === queryVersion) loading.value = false
  }
}
</script>

<template>
  <a-alert v-if="projectsError || error" class="business-alert" type="error" show-icon role="alert" :message="projectsError || error" />
  <a-form class="business-panel business-row" layout="vertical" @submit="load">
    <a-form-item label="对比业务月份" html-for="comparison-month" required>
      <a-input id="comparison-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-form-item label="对比品牌项目" html-for="comparison-projects" required>
      <a-select id="comparison-projects" v-model:value="selectedProjects" aria-label="对比品牌项目" mode="multiple" show-arrow
        show-search option-filter-prop="label" :loading="projectsLoading" :options="projectOptions" max-tag-count="responsive"
        placeholder="至少选择两个品牌项目" not-found-content="暂无可选品牌项目" />
    </a-form-item>
    <a-button v-if="projectsError" @click="emit('retryProjects')">重试读取项目</a-button>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!canLoad" :loading="loading">查询品牌对比</a-button>
  </a-form>

  <section v-if="result || loading" class="business-panel business-table" aria-label="品牌月度 GSV 对比">
    <p v-if="result" class="muted" role="status">{{ result.period_month.slice(0, 7) }} · {{ result.items.length }} 个品牌项目</p>
    <a-table row-key="id" :data-source="result?.items ?? []" :columns="columns" :loading="loading" :scroll="{ x: 750 }"
      :pagination="{ pageSize: 12, showSizeChanger: false }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'project'">
          <strong>{{ record.project_name }}</strong><br>
          <span class="muted">{{ record.project_code }}<template v-if="record.department_name"> · {{ record.department_name }}</template></span>
        </template>
        <template v-else-if="column.key === 'gsv'">
          <span>{{ formatDecimal(record.gsv) }}</span><br v-if="record.metric_revision" />
          <span v-if="record.metric_revision" class="muted">经营 V{{ record.metric_revision }}</span>
        </template>
        <template v-else-if="column.key === 'gsv_target'">
          <span>{{ formatDecimal(record.gsv_target) }}</span><br v-if="record.target_revision" />
          <span v-if="record.target_revision" class="muted">目标 V{{ record.target_revision }}</span>
        </template>
        <strong v-else-if="record.gsv_progress !== null">{{ formatDecimal(record.gsv_progress) }}%</strong>
        <span v-else class="muted">{{ issueLabels[record.progress_issue as ProgressIssue] }}</span>
      </template>
    </a-table>
  </section>
</template>
