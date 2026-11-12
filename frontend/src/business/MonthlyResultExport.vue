<script setup lang="ts">
/** 先核对已确认结果的交付范围，再下载所选月份或版本的 CSV。 */
import { computed, ref, watch } from 'vue'
import { downloadAttachment, errorMessage, request } from '../platform/api'

type Scope = 'MONTH' | 'DEPARTMENT' | 'VERSION'
interface Choice { id: number; label: string }
interface ExportStatus {
  status_code: 'READY' | 'EMPTY'; can_export: boolean; record_count: number; needs_review_count: number; historical_count: number
}

const props = defineProps<{
  kind: 'performance' | 'cost'; month: string; versions: Choice[]; departments?: Choice[]; disabled?: boolean
}>()
const open = ref(false)
const scope = ref<Scope>('MONTH')
const versionId = ref<number>()
const departmentId = ref<number>()
const loading = ref(false)
const downloading = ref(false)
const status = ref<ExportStatus>()
const failure = ref('')
let generation = 0
const performance = computed(() => props.kind === 'performance')
const title = computed(() => performance.value ? '导出绩效结果' : '导出人员成本')
const endpoint = computed(() => performance.value ? '/api/preview/performance-results/export' : '/api/preview/employee-costs/export')
const modes = computed(() => [
  performance.value ? { value: 'MONTH', label: '核对本月确认结果' } : { value: 'DEPARTMENT', label: '按成本归属部门' },
  { value: 'VERSION', label: '指定确认版本' },
])
const query = computed(() => {
  if (!props.month || props.disabled) return ''
  const params = new URLSearchParams({ period_month: `${props.month}-01` })
  if (scope.value === 'VERSION') {
    if (!props.versions.some(row => row.id === versionId.value)) return ''
    params.set(performance.value ? 'result_id' : 'cost_id', String(versionId.value))
  } else if (scope.value === 'DEPARTMENT') {
    if (!props.departments?.some(row => row.id === departmentId.value)) return ''
    params.set('department_id', String(departmentId.value))
  }
  return params.toString()
})
const options = (choices: Choice[] | undefined) => (choices ?? []).map(row => ({ value: row.id, label: row.label }))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function show() {
  scope.value = performance.value ? 'MONTH' : 'DEPARTMENT'
  versionId.value = undefined
  departmentId.value = undefined
  open.value = true
}

async function readStatus() {
  const token = ++generation
  status.value = undefined
  loading.value = false
  if (!open.value || !query.value) return
  loading.value = true
  try {
    const result = await request<ExportStatus>(`${endpoint.value}/?${query.value}`)
    if (token === generation && open.value) status.value = result
  } catch (error) {
    if (token === generation && open.value) failure.value = errorMessage(error)
  } finally {
    if (token === generation) loading.value = false
  }
}

watch([open, query], () => {
  failure.value = ''
  void readStatus()
})

async function download() {
  if (!status.value?.can_export || !query.value || loading.value || downloading.value) return
  downloading.value = true
  failure.value = ''
  try {
    const name = `${props.kind}-${props.month}.csv`
    await downloadAttachment(`${endpoint.value}.csv?${query.value}`, name, 'text/csv')
    open.value = false
  } catch (error) {
    failure.value = errorMessage(error)
    await readStatus()
  } finally {
    downloading.value = false
  }
}
</script>

<template>
  <a-button :disabled="disabled || !month" @click="show">{{ title }}</a-button>
  <a-modal wrap-class-name="business-dialog" :open="open" :title="title" ok-text="下载 CSV" cancel-text="关闭"
    :confirm-loading="downloading" :ok-button-props="{ disabled: !status?.can_export || !query || loading }"
    :keyboard="!downloading" :mask-closable="false" @ok="download" @cancel="!downloading && (open = false)">
    <p><strong>{{ month }}</strong> {{ performance ? '绩效核算月' : '成本归属月' }}</p>
    <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure">
      <template #action><a-button size="small" :disabled="loading || downloading || !query" @click="failure = ''; readStatus()">重新读取</a-button></template>
    </a-alert>
    <a-form layout="vertical" :disabled="downloading">
      <a-form-item label="导出范围" html-for="monthly-export-scope" required>
        <a-select id="monthly-export-scope" v-model:value="scope" aria-label="导出范围" :options="modes" :get-popup-container="popup" />
      </a-form-item>
      <a-form-item v-if="scope === 'DEPARTMENT'" label="成本归属部门" html-for="monthly-export-department" required>
        <a-select id="monthly-export-department" v-model:value="departmentId" aria-label="成本归属部门" show-search option-filter-prop="label"
          :options="options(departments)" :get-popup-container="popup" placeholder="选择当前确认成本的归属部门" />
      </a-form-item>
      <a-form-item v-if="scope === 'VERSION'" :label="performance ? '确认绩效版本' : '确认成本版本'" html-for="monthly-export-version" required>
        <a-select id="monthly-export-version" v-model:value="versionId" :aria-label="performance ? '确认绩效版本' : '确认成本版本'"
          show-search option-filter-prop="label" :options="options(versions)" :get-popup-container="popup" placeholder="选择要核对的确认版本" />
      </a-form-item>
    </a-form>
    <a-spin v-if="loading" aria-label="读取导出范围" />
    <p v-if="status?.status_code === 'EMPTY'" class="muted">所选范围暂无已确认记录。</p>
    <template v-if="status?.can_export">
      <dl class="monthly-export-counts" aria-label="导出记录统计">
        <div><dt>确认记录</dt><dd>{{ status.record_count }} 条</dd></div>
        <div v-if="performance"><dt>待复核</dt><dd>{{ status.needs_review_count }} 条</dd></div>
        <div v-if="status.historical_count"><dt>历史确认</dt><dd>{{ status.historical_count }} 条</dd></div>
      </dl>
      <p v-if="performance" class="muted">文件标明确认版本状态和冻结应发中的直接采用情况。待复核记录供历史核对。</p>
      <p v-else class="muted">文件提供确认成本版本、归属和成本合计。</p>
    </template>
  </a-modal>
</template>

<style scoped>
.monthly-export-counts { display: grid; grid-template-columns: repeat(auto-fit, minmax(86px, 1fr)); gap: 8px 12px; margin: 12px 0; }
.monthly-export-counts dt { color: var(--muted); }
.monthly-export-counts dd { margin: 4px 0 0; font-weight: 600; font-variant-numeric: tabular-nums; }
</style>
