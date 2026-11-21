<script setup lang="ts">
/** 从本批次定位任用，并按核算阶段展示当前来源需要处理的事项。 */
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface Option { id: number; label: string }
interface Source { source_code: 'ATTENDANCE' | 'WAGE_STANDARD' | 'SOCIAL' | 'TAX'; id: number; version: number; valid_from?: string; valid_to?: string }
interface Stage {
  stage_code: 'TRIAL' | 'GROSS' | 'NET'
  status_code: 'BLOCKED' | 'ACTION_REQUIRED' | 'READY' | 'DONE'
  issues: { code: string; message: string }[]
  sources: Source[]
}
interface Readiness {
  batch_id: number; employment_id: number; employee_no: string
  period_month: string; business_period_start: string; business_period_end: string; stages: Stage[]
}

const props = defineProps<{ batchId: number; batchLabel: string }>()
const base = '/api/preview/payroll/source-readiness/'
const visible = ref(false)
const selection = ref<number>()
const selectedOption = ref<Option>()
const query = ref('')
const candidates = ref<Option[]>([])
const hasMore = ref(false)
const searching = ref(false)
const searchError = ref('')
const loading = ref(false)
const failure = ref('')
const result = ref<Readiness>()
const refresh = ref(0)

const stageLabels = { TRIAL: '试算应发', GROSS: '确认应发', NET: '确认实发' }
const statusLabels = { BLOCKED: '待补齐', ACTION_REQUIRED: '需人工核对', READY: '来源已齐', DONE: '已完成' }
const colors = { BLOCKED: 'orange', ACTION_REQUIRED: 'gold', READY: 'blue', DONE: 'success' }
const nextStep = {
  TRIAL: '可进入试算，并选择适用的绩效与调整。',
  GROSS: '试算采用的来源可继续确认应发。',
  NET: '确认税额与个人社保可用于本版实发。',
}
const sourceLabels = { ATTENDANCE: '月度出勤', WAGE_STANDARD: '工资标准', SOCIAL: '社保账单', TAX: '财务税额' }
const options = computed(() => {
  const merged = new Map(candidates.value.map(item => [item.id, item]))
  if (selectedOption.value) merged.set(selectedOption.value.id, selectedOption.value)
  return [...merged.values()].map(item => ({ value: item.id, label: item.label }))
})

watch(() => props.batchId, () => { visible.value = false })

watch([visible, () => props.batchId, query], async ([open, batchId, search], _, onCleanup) => {
  candidates.value = []
  hasMore.value = false
  searchError.value = ''
  searching.value = open
  if (!open) return
  let current = true
  onCleanup(() => { current = false })
  try {
    const params = new URLSearchParams({ batch_id: String(batchId), q: search.trim().slice(0, 128) })
    const response = await request<{ items: Option[]; has_more: boolean }>(`${base}options/?${params}`)
    if (current) { candidates.value = response.items; hasMore.value = response.has_more }
  } catch (error) {
    if (current) searchError.value = errorMessage(error)
  } finally { if (current) searching.value = false }
})

watch([visible, () => props.batchId, selection, refresh], async ([open, batchId, employmentId], _, onCleanup) => {
  result.value = undefined
  failure.value = ''
  loading.value = false
  if (!open || !employmentId) return
  let current = true
  onCleanup(() => { current = false })
  loading.value = true
  try {
    const params = new URLSearchParams({ batch_id: String(batchId), employment_id: String(employmentId) })
    const response = await request<Readiness>(`${base}?${params}`)
    if (current && response.batch_id === batchId && response.employment_id === employmentId) result.value = response
  } catch (error) {
    if (current) failure.value = errorMessage(error)
  } finally { if (current) loading.value = false }
})

function selectEmployment(value?: number) {
  selectedOption.value = candidates.value.find(item => item.id === value) ??
    (selectedOption.value?.id === value ? selectedOption.value : undefined)
  selection.value = value
}
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function openForEmployment(id: number, label: string) {
  query.value = ''
  selectedOption.value = { id, label }
  selection.value = id
  visible.value = true
}

function openSelector() {
  query.value = ''
  selection.value = undefined
  selectedOption.value = undefined
  visible.value = true
}

defineExpose({ openForEmployment })
</script>

<template>
  <a-button @click="openSelector">核对计薪来源</a-button>
  <a-modal :open="visible" title="计薪来源检查" :width="620" wrap-class-name="business-dialog"
    :mask-closable="false" @cancel="visible = false">
    <p><strong>{{ batchLabel }}</strong></p>
    <a-form layout="vertical">
      <a-form-item label="核对任用" html-for="readiness-employment"
        :help="hasMore ? '还有更多任用，请输入姓名或工号缩小范围。' : undefined">
        <a-select id="readiness-employment" :value="selection" aria-label="核对任用" show-search allow-clear
          :filter-option="false" :options="options" :loading="searching" :get-popup-container="popup"
          placeholder="选择或搜索姓名、工号" :not-found-content="searching ? '正在查找…' : '没有匹配的任用'"
          @search="query = $event" @update:value="selectEmployment" />
      </a-form-item>
    </a-form>
    <a-alert v-if="searchError" class="business-alert" type="error" show-icon :message="searchError" />
    <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure" />
    <p v-if="loading" role="status" class="muted">正在核对当前来源…</p>
    <p v-else-if="!selection" class="muted">选择任用后可核对来源。检查过程不生成工资结果。</p>
    <section v-if="result" aria-label="分阶段计薪来源">
      <p class="muted readiness-period">{{ result.period_month.slice(0, 7) }} 工资 · 工号 {{ result.employee_no }}<br>
        批次业务期间 {{ result.business_period_start }} 至 {{ result.business_period_end }} 前</p>
      <ul class="business-list readiness-stages">
        <li v-for="stage in result.stages" :key="stage.stage_code" :aria-label="stageLabels[stage.stage_code]">
          <div class="business-actions">
            <h3>{{ stageLabels[stage.stage_code] }}</h3>
            <a-tag :color="colors[stage.status_code]">{{ statusLabels[stage.status_code] }}</a-tag>
          </div>
          <p v-if="stage.status_code === 'READY'" class="muted">{{ nextStep[stage.stage_code] }}</p>
          <ul v-if="stage.issues.length" class="readiness-issues">
            <li v-for="issue in stage.issues" :key="issue.code">{{ issue.message }}</li>
          </ul>
          <ul v-if="stage.sources.length" class="readiness-sources muted" aria-label="可核对的来源">
            <li v-for="source in stage.sources" :key="source.source_code + ':' + source.id + ':' + (source.valid_from ?? '')">
              {{ sourceLabels[source.source_code] }} V{{ source.version }} · #{{ source.id }}<template v-if="source.valid_from">
                · {{ source.valid_from }} 至 {{ source.valid_to }} 前</template>
            </li>
          </ul>
        </li>
      </ul>
    </section>
    <template #footer>
      <a-button v-if="selection" :loading="loading" @click="refresh += 1">重新检查</a-button>
      <a-button @click="visible = false">关闭</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.readiness-period { line-height: 1.65; }
.readiness-stages { margin-bottom: 0; }
.readiness-stages > li { padding: 12px 0; }
.readiness-stages > li:last-child { border-bottom: 0; }
h3 { margin: 0; color: var(--ink); font-size: 15px; font-weight: 650; }
.readiness-stages p { margin: 6px 0 0; }
.readiness-issues { margin: 6px 0 0; padding-left: 18px; }
.readiness-sources { display: grid; gap: 4px; margin: 6px 0 0; padding: 0; list-style: none; }
</style>
