<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 登记由业务核对的项目月度经营事实，并查看确认版本。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Modal } from 'ant-design-vue'
import { ApiError, errorMessage, request } from '../platform/api'
import MonthlyOperatingRollup from './MonthlyOperatingRollup.vue'
import './records.css'

interface Project { id: number; project_code: string; name: string }
interface ProjectVersion { id: number; revision_no: number; effective_from_on: string; department_name: string }
interface MonthlyMetric {
  id: number; revision_no: number; project_revision_no: number; period_month: string; status_code: string; is_current: boolean
  is_rollup: boolean
  live_duration_seconds: number; total_gmv: string | null; total_ad_spend: string | null; final_gsv: string | null
  source_record_key: string; source_version_key: string; source_reference: string | null
  gsv_confirmation_note: string | null; confirmed_at: string | null
  requires_no_live_review?: boolean; stale_no_live_dates?: string[]
  requires_live_review?: boolean; stale_live_session_ids?: number[]
}
interface MonthContext { items: MonthlyMetric[]; project_versions: ProjectVersion[] }
interface RollupEvidence {
  gsv_basis: { id: number; revision_no: number; final_gsv: string } | null
  rollup: { days: { business_date: string; no_live_review?: { id: number; revision_no: number; basis: string; status_code: string } | null; sessions: {
    session_id: number; room_name: string; intervals: { id: number; revision_no: number; end_capture_id: number; baseline_capture_id: number | null }[]
  }[] }[] }
}

const base = '/api/preview/monthly-metrics/'
const projects = ref<Project[]>([])
const projectId = ref<number>()
const month = ref('')
const businessToday = ref('')
const context = ref<MonthContext>()
const loadedScope = ref('')
const loading = ref(true)
const saving = ref(false)
const confirming = ref<number>()
const failure = ref('')
const formFailure = ref('')
const notice = ref('')
const editor = ref(false)
const detail = ref<MonthlyMetric>()
const detailEvidence = ref<RollupEvidence>()
const detailFailure = ref('')
const draft = reactive({ versionId: undefined as number | undefined, duration: '', gmv: '', adSpend: '', gsv: '', note: '', reference: '' })
let loadingSequence = 0
let sourceKey = ''
let untouchedDraft = ''

const scope = computed(() => projectId.value && month.value ? `${projectId.value}/${month.value}` : '')
const scopeMatches = computed(() => !!scope.value && scope.value === loadedScope.value)
const projectOptions = computed(() => projects.value.map(project => ({ value: project.id, label: `${project.name} · ${project.project_code}` })))
const versions = computed(() => context.value?.project_versions.map(version => ({
  value: version.id, label: `第 ${version.revision_no} 版 · ${version.department_name} · ${version.effective_from_on} 起`,
})) ?? [])
const columns = [
  { key: 'version', title: '经营版本', width: 120 },
  { key: 'gmv', title: 'GMV（元）', dataIndex: 'total_gmv', width: 132 },
  { key: 'ad_spend', title: '投放消耗（元）', dataIndex: 'total_ad_spend', width: 132 },
  { key: 'gsv', title: '最终 GSV（元）', dataIndex: 'final_gsv', width: 145 },
  { key: 'duration', title: '实播时长（秒）', dataIndex: 'live_duration_seconds', width: 122 },
  { key: 'status', title: '状态', width: 130 },
  { key: 'action', title: '操作', width: 126 },
]
const statuses: Record<string, string> = { DRAFT: '待确认', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const amountKeys = ['gmv', 'ad_spend', 'gsv']
const rollupValueKeys = ['gmv', 'ad_spend', 'duration']
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

async function reload() {
  const sequence = ++loadingSequence
  if (!scope.value) { loading.value = false; return }
  const requestedScope = scope.value
  const query = new URLSearchParams({ project_id: String(projectId.value), period_month: `${month.value}-01` })
  loading.value = true
  failure.value = ''
  try {
    const result = await request<MonthContext>(`${base}?${query}`)
    if (sequence === loadingSequence) { context.value = result; loadedScope.value = requestedScope }
  } catch (error) {
    if (sequence === loadingSequence) failure.value = errorMessage(error)
  } finally {
    if (sequence === loadingSequence) loading.value = false
  }
}

function openEditor() {
  const available = context.value?.project_versions ?? []
  Object.assign(draft, { versionId: available.length === 1 ? available[0]?.id : undefined,
    duration: '', gmv: '', adSpend: '', gsv: '', note: '', reference: '' })
  sourceKey = crypto.randomUUID()
  untouchedDraft = JSON.stringify(draft)
  formFailure.value = ''
  editor.value = true
}

function closeEditor() {
  if (saving.value) return
  if (untouchedDraft === JSON.stringify(draft)) editor.value = false
  else Modal.confirm({ title: '放弃未保存的月度经营登记？', okText: '放弃', cancelText: '继续填写', onOk: () => { editor.value = false } })
}

async function save() {
  if (!scopeMatches.value || saving.value) return
  const duration = Number(draft.duration)
  if (!draft.versionId || !/^\d+$/.test(draft.duration) || !Number.isSafeInteger(duration) || duration >= 2 ** 31) {
    formFailure.value = '请选择项目归属版本，并填写非负整数的实播时长。'
    return
  }
  if (draft.gsv.trim() && !draft.note.trim()) {
    formFailure.value = '登记最终 GSV 时，请填写 GSV 确认来源。'
    return
  }
  saving.value = true
  formFailure.value = ''
  try {
    const record = await request<MonthlyMetric>(base, 'POST', {
      project_id: projectId.value, project_version_id: draft.versionId, period_month: `${month.value}-01`,
      live_duration_seconds: duration, total_gmv: draft.gmv.trim() || undefined,
      total_ad_spend: draft.adSpend.trim() || undefined, final_gsv: draft.gsv.trim() || undefined,
      source_reference: draft.reference.trim() || undefined, gsv_confirmation_note: draft.note.trim() || undefined,
      source_record_key: sourceKey, source_version_key: '1',
    })
    editor.value = false
    notice.value = `已登记第 ${record.revision_no} 版。`
    await reload()
  } catch (error) { formFailure.value = errorMessage(error) } finally { saving.value = false }
}

async function confirm(record: MonthlyMetric) {
  if (record.requires_no_live_review || record.requires_live_review) return
  confirming.value = record.id
  const requestedScope = scope.value
  try {
    const confirmed = await request<MonthlyMetric>(`${base}${record.id}/confirm/`, 'POST', {})
    if (scope.value === requestedScope) { notice.value = `已确认第 ${confirmed.revision_no} 版。`; await reload() }
  } catch (error) {
    if (scope.value === requestedScope) {
      if (record.is_rollup && error instanceof ApiError && [400, 409].includes(error.status)) {
        await reload()
        if (scope.value === requestedScope) {
          failure.value = context.value?.items.find(item => item.id === record.id)?.requires_no_live_review
            ? '该汇总草稿采用的无实播确认已失效，请重新汇总实播。' : '该汇总草稿的来源已变化或仍待核对。请重新登记汇总。'
        }
      } else failure.value = errorMessage(error)
    }
  } finally { confirming.value = undefined }
}

async function rollupSaved(revision: number) {
  notice.value = `已登记第 ${revision} 版汇总草稿。`
  await reload()
}

async function openDetail(record: MonthlyMetric) {
  detail.value = record
  detailEvidence.value = undefined
  detailFailure.value = ''
  if (!record.is_rollup) return
  try {
    const query = new URLSearchParams({ project_id: String(projectId.value) })
    const result = await request<RollupEvidence>(`${base}${record.id}/rollup-evidence/?${query}`)
    if (detail.value?.id === record.id) detailEvidence.value = result
  } catch (error) {
    if (detail.value?.id === record.id) detailFailure.value = errorMessage(error)
  }
}

watch(scope, () => { notice.value = ''; detail.value = undefined; void reload() })
onMounted(async () => {
  try {
    const [list, config] = await Promise.all([
      request<{ items: Project[] }>('/api/preview/projects/'), request<{ target_month: string; today: string }>('/api/preview/options/'),
    ])
    projects.value = list.items
    projectId.value = list.items[0]?.id
    businessToday.value = config.today
    month.value = config.target_month.slice(0, 7)
    if (!list.items.length) loading.value = false
  } catch (error) { failure.value = errorMessage(error); loading.value = false }
})
</script>

<template>
  <div class="page-heading"><h1>月度经营</h1></div>
  <a-alert v-if="failure" type="error" class="business-alert" :message="failure" show-icon />
  <a-alert v-if="notice" type="success" class="business-alert" :message="notice" show-icon role="status" />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="reload">
    <a-form-item label="品牌项目" html-for="monthly-metric-project">
      <a-select id="monthly-metric-project" v-model:value="projectId" :options="projectOptions" show-search option-filter-prop="label" />
    </a-form-item>
    <a-form-item label="业务月份" html-for="monthly-metric-month">
      <a-input id="monthly-metric-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button :disabled="!scope" :loading="loading" html-type="submit">刷新</a-button>
    <a-button type="primary" :disabled="!scopeMatches || !versions.length" @click="openEditor">登记月度经营</a-button>
    <MonthlyOperatingRollup :project-id="projectId" :period-month="month" :today="businessToday" :versions="versions"
      :disabled="!scopeMatches || !versions.length || loading" @saved="rollupSaved" @day-review-changed="reload" />
  </a-form>
  <section class="business-panel business-table" aria-label="月度经营版本">
    <a-table row-key="id" size="middle" :columns="columns" :data-source="scopeMatches ? context?.items : []"
             :loading="loading" :scroll="{ x: 920 }" :pagination="{ pageSize: 12 }" :locale="{ emptyText: '暂无月度经营版本' }">
      <template #bodyCell="{ column, record, text }">
        <template v-if="column.key === 'version'">
          第 {{ record.revision_no }} 版
          <div v-if="record.is_rollup" class="muted">实播汇总</div>
        </template>
        <template v-else-if="record.is_current && (record.requires_no_live_review || record.requires_live_review) && rollupValueKeys.includes(column.key)">
          <span class="muted">待复核</span>
        </template>
        <template v-else-if="amountKeys.includes(column.key)">{{ formatDecimal(text) }}</template>
        <template v-else-if="column.key === 'status'">
          <a-tag :color="record.is_current ? 'green' : undefined">{{ record.is_current ? '当前已确认' : statuses[record.status_code] }}</a-tag>
          <div v-if="record.requires_no_live_review" class="metric-review-state">
            <a-tag color="warning">无实播来源待复核</a-tag>
          </div>
          <div v-if="record.requires_live_review" class="metric-review-state">
            <a-tag color="warning">实播更正待复核</a-tag>
          </div>
        </template>
        <template v-else-if="column.key === 'action'">
          <a-button type="link" size="small" @click="openDetail(record)">查看</a-button>
          <a-popconfirm v-if="record.status_code === 'DRAFT'" title="确认此月度经营版本？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
            <a-button type="link" size="small" :disabled="record.requires_no_live_review || record.requires_live_review"
              :loading="confirming === record.id">确认</a-button>
          </a-popconfirm>
        </template>
      </template>
    </a-table>
  </section>

  <a-modal wrap-class-name="business-dialog" :open="editor" title="登记月度经营" ok-text="保存登记" cancel-text="取消" :confirm-loading="saving"
           :mask-closable="false" @ok="save" @cancel="closeEditor">
    <a-alert v-if="formFailure" type="error" :message="formFailure" class="business-alert" show-icon />
    <a-form layout="vertical" :disabled="saving" :colon="false" @finish="save">
      <a-form-item label="项目归属版本" html-for="monthly-metric-version" extra="选择与该业务月相交的项目版本。" required>
        <a-select id="monthly-metric-version" v-model:value="draft.versionId" :options="versions" :get-popup-container="popupContainer" />
      </a-form-item>
      <div class="business-grid">
        <a-form-item label="实播时长（秒）" html-for="monthly-metric-duration" required>
          <a-input id="monthly-metric-duration" v-model:value="draft.duration" inputmode="numeric" />
        </a-form-item>
        <a-form-item label="GMV（元）" html-for="monthly-metric-gmv">
          <a-input id="monthly-metric-gmv" v-model:value="draft.gmv" inputmode="decimal" />
        </a-form-item>
        <a-form-item label="投放消耗（元）" html-for="monthly-metric-ad-spend">
          <a-input id="monthly-metric-ad-spend" v-model:value="draft.adSpend" inputmode="decimal" />
        </a-form-item>
        <a-form-item label="最终 GSV（元）" html-for="monthly-metric-gsv" extra="手工录入已核对的 GSV，待核对时留空。">
          <a-input id="monthly-metric-gsv" v-model:value="draft.gsv" inputmode="decimal" />
        </a-form-item>
      </div>
      <a-form-item label="GSV 确认来源" html-for="monthly-metric-note" :required="!!draft.gsv.trim()">
        <a-textarea id="monthly-metric-note" v-model:value="draft.note" :rows="2" :maxlength="4000" />
      </a-form-item>
      <a-form-item label="凭证或来源说明" html-for="monthly-metric-reference">
        <a-input id="monthly-metric-reference" v-model:value="draft.reference" :maxlength="255" />
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :open="!!detail" title="月度经营版本详情" :footer="null" @cancel="detail = undefined">
    <a-alert v-if="detail?.requires_live_review" type="warning" class="business-alert" show-icon message="实播更正待复核">
      <template #description>
        <div v-if="detail.stale_live_session_ids?.length">原场次编号 {{ detail.stale_live_session_ids.join('、') }}</div>
        <div>原时长、GMV 和投放消耗保留在历史中。确认的独立 GSV 仍可使用。</div>
      </template>
    </a-alert>
    <a-alert v-if="detail?.requires_no_live_review" type="warning" class="business-alert" show-icon message="无实播来源待复核">
      <template #description>
        <div v-if="detail.stale_no_live_dates?.length">待复核业务日 {{ detail.stale_no_live_dates.join('、') }}</div>
        <div>此处保留该版本原来的时长、GMV 和投放消耗。独立确认的 GSV 仍可使用。</div>
      </template>
    </a-alert>
    <dl v-if="detail" class="metric-detail">
      <dt>业务月份</dt><dd>{{ detail.period_month.slice(0, 7) }}</dd>
      <dt>经营版本</dt><dd>第 {{ detail.revision_no }} 版</dd>
      <dt>项目归属版本</dt><dd>第 {{ detail.project_revision_no }} 版</dd>
      <template v-if="detail.is_rollup">
        <dt>房间实播时长（秒）</dt><dd>{{ formatDecimal(detail.live_duration_seconds) }}</dd>
        <dt>GMV</dt><dd>{{ formatDecimal(detail.total_gmv, { empty: '待核对' }) }}</dd>
        <dt>投放消耗</dt><dd>{{ formatDecimal(detail.total_ad_spend, { empty: '待核对' }) }}</dd>
      </template>
      <dt>最终 GSV</dt><dd>{{ formatDecimal(detail.final_gsv, { empty: '未录入' }) }}</dd>
      <dt>GSV 确认来源</dt><dd>{{ detail.gsv_confirmation_note ?? '未录入' }}</dd>
      <dt>凭证或来源说明</dt><dd>{{ detail.source_reference ?? '未录入' }}</dd>
      <dt>来源编号</dt><dd>{{ detail.source_record_key }} · {{ detail.source_version_key }}</dd>
      <dt>确认时间（北京时间）</dt><dd>{{ detail.confirmed_at ? formatDateTime(detail.confirmed_at) : '待确认' }}</dd>
      <template v-if="detailEvidence?.gsv_basis">
        <dt>采用 GSV 版本</dt><dd>第 {{ detailEvidence.gsv_basis.revision_no }} 版 · #{{ detailEvidence.gsv_basis.id }}</dd>
      </template>
    </dl>
    <a-alert v-if="detailFailure" type="error" class="business-alert" show-icon :message="detailFailure" />
    <details v-if="detailEvidence" class="rollup-history">
      <summary>查看已冻结区间来源</summary>
      <ul class="business-list">
        <li v-for="day in detailEvidence.rollup.days" :key="day.business_date">
          <strong>{{ day.business_date }}</strong>
          <div v-if="day.no_live_review?.status_code === 'CONFIRMED'">
            已冻结无实播确认 · V{{ day.no_live_review.revision_no }} · #{{ day.no_live_review.id }} · {{ day.no_live_review.basis }}
          </div>
          <div v-for="session in day.sessions" :key="session.session_id">
            {{ session.room_name }} · 场次 #{{ session.session_id }}
            <div v-for="interval in session.intervals" :key="interval.id">
              区间 #{{ interval.id }} V{{ interval.revision_no }} · 结束读数 #{{ interval.end_capture_id }}
              <template v-if="interval.baseline_capture_id"> · 基线 #{{ interval.baseline_capture_id }}</template>
            </div>
          </div>
        </li>
      </ul>
    </details>
  </a-modal>
</template>

<style scoped>
.metric-detail { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 8px 16px; }
.metric-detail dt { color: var(--muted); }
.metric-detail dd { margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.rollup-history { margin-top: 12px; }
.metric-review-state { margin-top: 4px; }
</style>
