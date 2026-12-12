<script setup lang="ts">
/** 按业务生效时刻核对项目健康度和实际记录的变化。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

type Health = 'GREEN' | 'YELLOW' | 'RED'
type Evidence = 'RECORDED' | 'UNMARKED' | 'BEFORE_PROJECT' | 'HISTORY_MISSING' | 'HISTORY_AMBIGUOUS'
interface Version {
  id: number; revision_no: number; health_code: Health | null; project_status_code: 'ONGOING' | 'ENDED'
  effective_from_at: string; effective_to_at: string | null; recorded_at: string; change_reason: string | null
}
interface Change extends Version { previous_health_code: Health | null; change_code: 'INITIAL' | 'CHANGED' | 'GAP' }
interface Report {
  project_id: number; as_of: string; as_of_status: Evidence; as_of_version: Version | null; items: Change[]
  total_count: number; page: number; page_size: number
}

const props = defineProps<{ projectId: number; revisionNo: number }>()
const endpoint = '/api/preview/project-lifecycle/health-history/'
const health = { GREEN: '绿灯 · 正常', YELLOW: '黄灯 · 数据异常', RED: '红灯 · 极端异常或亏损' }
const healthColor = { GREEN: 'success', YELLOW: 'warning', RED: 'error' }
const healthLabel = (code: Health | null) => code ? health[code] : '未标记'
const evidenceMessages = {
  RECORDED: '', UNMARKED: '该时刻有项目版本，尚未标记健康度。', BEFORE_PROJECT: '该时刻早于项目开始。',
  HISTORY_MISSING: '该时刻没有可采用的项目历史版本。', HISTORY_AMBIGUOUS: '该时刻有多个重叠的项目版本，需核对历史。',
}
const draft = ref('')
const applied = ref('')
const report = ref<Report>()
const loading = ref(false)
const failure = ref('')
const selected = computed(() => report.value?.project_id === props.projectId ? report.value : undefined)
let generation = 0

async function load(page = 1, asOf = applied.value) {
  const token = ++generation
  const query = new URLSearchParams({ project_id: String(props.projectId), page: String(page) })
  if (asOf) query.set('as_of', asOf)
  loading.value = true
  failure.value = ''
  try {
    const result = await request<Report>(`${endpoint}?${query}`)
    if (token !== generation) return
    report.value = result
    if (!asOf && !draft.value) draft.value = result.as_of.slice(0, 19)
    applied.value = result.as_of.replace(/[+-]\d{2}:\d{2}$/, '')
  } catch (error) {
    if (token !== generation) return
    failure.value = errorMessage(error)
    report.value = undefined
  } finally {
    if (token === generation) loading.value = false
  }
}

function search() {
  report.value = undefined
  void load(1, draft.value)
}

function changePage(page: number) {
  void load(page)
}

watch(() => props.projectId, () => {
  draft.value = ''
  applied.value = ''
  report.value = undefined
  void load(1, '')
}, { immediate: true })
watch(() => props.revisionNo, () => void load(1))
</script>

<template>
  <form class="health-query" @submit.prevent="search">
    <a-form-item label="核对时刻（北京时间）" html-for="project-health-as-of">
      <a-input id="project-health-as-of" v-model:value="draft" type="datetime-local" step="1" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :loading="loading">查询健康度</a-button>
  </form>
  <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure" />
  <p v-if="loading && !selected" class="muted" role="status">正在读取项目健康度…</p>
  <template v-if="selected">
    <section class="health-evidence" aria-label="指定时刻健康度">
      <div class="health-heading">
        <strong>{{ formatDateTime(selected.as_of) }}（北京时间）</strong>
        <a-tag v-if="selected.as_of_version?.health_code" :color="healthColor[selected.as_of_version.health_code]">
          {{ healthLabel(selected.as_of_version.health_code) }}
        </a-tag>
      </div>
      <p v-if="selected.as_of_status !== 'RECORDED'" class="muted">{{ evidenceMessages[selected.as_of_status] }}</p>
      <template v-if="selected.as_of_version">
        <p>项目 V{{ selected.as_of_version.revision_no }} · #{{ selected.as_of_version.id }} · {{ selected.as_of_version.project_status_code === 'ENDED' ? '已结束' : '存续' }}</p>
        <div class="muted">{{ formatDateTime(selected.as_of_version.effective_from_at) }} 起<span v-if="selected.as_of_version.effective_to_at">，至 {{ formatDateTime(selected.as_of_version.effective_to_at) }} 前</span></div>
        <div v-if="selected.as_of_version.change_reason" class="health-reason">版本原因 {{ selected.as_of_version.change_reason }}</div>
      </template>
    </section>
    <h3>健康度变化</h3>
    <p v-if="!selected.items.length" class="muted">暂无已登记的健康度变化。</p>
    <ul v-else class="business-list">
      <li v-for="item in selected.items" :key="item.id">
        <div class="health-heading">
          <span v-if="item.change_code === 'CHANGED'">{{ healthLabel(item.previous_health_code) }} →</span>
          <span v-else-if="item.change_code === 'GAP'" class="muted">上一状态待核对</span>
          <span v-else class="muted">首条标记</span>
          <a-tag :color="item.health_code ? healthColor[item.health_code] : undefined">{{ healthLabel(item.health_code) }}</a-tag>
        </div>
        <div class="muted">{{ formatDateTime(item.effective_from_at) }} 生效 · 项目 V{{ item.revision_no }} · #{{ item.id }}</div>
        <div v-if="item.change_reason" class="health-reason">{{ item.change_reason }}</div>
      </li>
    </ul>
    <a-pagination v-if="selected.total_count > selected.page_size" :current="selected.page" :page-size="selected.page_size"
      :total="selected.total_count" :show-size-changer="false" :disabled="loading" @change="changePage" />
  </template>
</template>

<style scoped>
.health-query { display: flex; align-items: end; gap: 12px; flex-wrap: wrap; }
.health-query :deep(.ant-form-item) { margin-bottom: 0; }
.health-evidence { padding: 12px 14px; margin: 16px 0 20px; border: 1px solid var(--line); border-radius: var(--radius); }
.health-evidence p { margin: 6px 0; }
.health-heading { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.health-reason { overflow-wrap: anywhere; margin-top: 4px; }
@media (max-width: 480px) { .health-query :deep(.ant-form-item) { flex: 1 0 100%; } }
</style>
