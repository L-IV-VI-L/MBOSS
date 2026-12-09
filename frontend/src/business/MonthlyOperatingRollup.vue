<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 核对各业务日实播及无实播确认后登记月度经营汇总草稿。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, nextTick, ref } from 'vue'
import { Modal } from 'ant-design-vue'
import { ApiError, errorMessage, request } from '../platform/api'

interface GsvSource {
  id: number; revision_no: number; final_gsv: string; gsv_confirmation_note: string
}
interface SessionEvidence {
  session_id: number; room_name: string; issues: string[]
  intervals: { id: number; revision_no: number; end_capture_id: number; baseline_capture_id: number | null }[]
}
interface BusinessDayReview {
  id: number; business_date: string; revision_no: number; decision_code: 'NO_LIVE' | 'REVOKED'; basis: string
  reviewed_at: string; status_code: 'CONFIRMED' | 'REVOKED' | 'STALE' | 'SUPERSEDED'
  blocking_session_ids: number[]; invalidated_at: string | null; invalidated_by_session_id: number | null
}
interface Day {
  business_date: string; live_duration_seconds: number | null; total_gmv: string | null; total_ad_spend: string | null
  confirmed_session_count: number; pending_session_ids: number[]; sessions: SessionEvidence[]; issues: string[]
  no_live_review?: BusinessDayReview | null; blocking_session_ids?: number[]
}
interface Rollup {
  window: { starts_on: string; ends_on: string } | null; days: Day[]; days_without_records: number; issues: string[]
  live_duration_seconds: number | null; total_gmv: string | null; total_ad_spend: string | null
  unassigned_business_day_session_ids: number[]; is_ready: boolean; rollup_token: string
  gsv_options: GsvSource[]; current_monthly_metric_id: number | null; current_gsv_requires_review: boolean
  current_rollup_requires_live_review?: boolean; stale_live_session_ids?: number[]
  confirmed_no_live_days?: number
}
interface VersionChoice { value: number; label: string }
type ReviewMode = 'create' | 'correct' | 'reconfirm' | 'revoke'

const props = defineProps<{ projectId?: number; periodMonth: string; today: string; versions: VersionChoice[]; disabled: boolean }>()
const emit = defineEmits<{ saved: [revision: number]; 'day-review-changed': [] }>()
const base = '/api/preview/monthly-metrics/rollup/'
const reviewsEndpoint = '/api/preview/monthly-metrics/business-day-reviews/'
const open = ref(false)
const rollup = ref<Rollup>()
const fresh = ref(false)
const loading = ref(false)
const saving = ref(false)
const failure = ref('')
const review = ref('')
const versionId = ref<number>()
const gsvId = ref<number>()
const focusedDay = ref<Day>()
const dayHeading = ref<HTMLElement>()
const dayHistory = ref<BusinessDayReview[]>([])
const historyLoading = ref(false)
const historyError = ref('')
const reviewMode = ref<ReviewMode>()
const absenceDate = ref('')
const absenceBasis = ref('')
const absenceBaseline = ref<BusinessDayReview>()
const absenceSaving = ref(false)
const absenceFailure = ref('')
const absenceNotice = ref('')
let sourceKey = ''
let submitted = ''
let generation = 0
let historyGeneration = 0
let absenceRequest: { content: string; key: string } | undefined

const issues: Record<string, string> = {
  NO_PROJECT_WINDOW: '该月无项目有效经营期间。',
  NO_CONFIRMED_SESSIONS: '未见已确认实播，且有效期间内仍有待核业务日。',
  PENDING_SESSIONS: '有实播待确认。',
  UNASSIGNED_BUSINESS_DAY: '有实播未确认归属业务日。',
  ROOM_OVERLAP: '同一直播间的实播时段重叠。',
  INTERVAL_OVERLAP: '已确认经营区间存在重叠。',
  INCOMPLETE_INTERVAL_COVERAGE: '当前确认区间未完整覆盖实际实播。',
  GMV_MISSING_OR_INVALID: 'GMV 缺失或超出可汇总范围。',
  AD_SPEND_MISSING_OR_INVALID: '投放消耗缺失或超出可汇总范围。',
  ROLLUP_LIMIT: '汇总数值超出可保存范围。',
}
const columns = [
  { key: 'date', title: '业务日', dataIndex: 'business_date', width: 120 },
  { key: 'seconds', title: '房间实播秒数', dataIndex: 'live_duration_seconds', width: 120 },
  { key: 'gmv', title: 'GMV（元）', dataIndex: 'total_gmv', width: 125 },
  { key: 'spend', title: '投放消耗（元）', dataIndex: 'total_ad_spend', width: 125 },
  { key: 'status', title: '核对结果', width: 210 },
  { key: 'evidence', title: '操作', width: 100 },
]
const gsvOptions = computed(() => rollup.value?.gsv_options.map(source => ({
  value: source.id, label: `第 ${source.revision_no} 版 · GSV ${formatDecimal(source.final_gsv)}`,
})) ?? [])
const chosenGsv = computed(() => rollup.value?.gsv_options.find(source => source.id === gsvId.value))
const gsvSelectionRequired = computed(() => !!gsvOptions.value.length || !!rollup.value?.current_gsv_requires_review)
const canSave = computed(() => fresh.value && !!rollup.value?.is_ready && !!versionId.value && !!review.value.trim()
  && (!gsvSelectionRequired.value || !!chosenGsv.value) && !loading.value && !saving.value && !reviewMode.value && !absenceSaving.value)
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const reviewStatuses = { CONFIRMED: '已确认', REVOKED: '已撤销', STALE: '已失效', SUPERSEDED: '已被替代' }
const reviewTitles: Record<ReviewMode, string> = {
  create: '登记无实播', correct: '更正无实播', reconfirm: '重新确认无实播', revoke: '撤销无实播确认',
}
const reviewActions: Record<ReviewMode, string> = {
  create: '确认无实播', correct: '确认更正', reconfirm: '确认无实播', revoke: '确认撤销',
}
const calendarDays = computed<Day[]>(() => {
  const window = rollup.value?.window
  if (!window) return []
  const known = new Map(rollup.value?.days.map(day => [day.business_date, day]))
  const days = []
  const date = new Date(window.starts_on + 'T00:00:00Z')
  for (let index = 0; index < 31; index += 1, date.setUTCDate(date.getUTCDate() + 1)) {
    const key = date.toISOString().slice(0, 10)
    if (key > window.ends_on) break
    days.push(known.get(key) ?? { business_date: key, live_duration_seconds: null, total_gmv: null, total_ad_spend: null,
      confirmed_session_count: 0, pending_session_ids: [], sessions: [], issues: [] })
  }
  return days
})
const lastReviewDay = computed(() => {
  const end = rollup.value?.window?.ends_on
  return end && props.today ? (end < props.today ? end : props.today) : undefined
})
const dateForReview = computed(() => calendarDays.value.find(day => day.business_date === absenceDate.value))
const latestReview = computed(() => dayHistory.value[0])
const reviewDay = computed(() => calendarDays.value.find(day => day.business_date === focusedDay.value?.business_date))

function hasLiveEvidence(day: Day) {
  return !!(day.confirmed_session_count || day.sessions.length || day.pending_session_ids.length || day.blocking_session_ids?.length)
}

function unlistedBlockers(day: Day) {
  return (day.blocking_session_ids ?? []).filter(id =>
    !day.pending_session_ids.includes(id) && !day.sessions.some(session => session.session_id === id),
  )
}

function dayState(day: Day) {
  if (day.no_live_review?.status_code === 'CONFIRMED' && !hasLiveEvidence(day)) return 'NO_LIVE'
  if (day.issues.length || day.pending_session_ids.length || unlistedBlockers(day).length) return 'PENDING'
  if (hasLiveEvidence(day)) return 'LIVE'
  return 'EMPTY'
}

const unrecordedDays = computed(() => calendarDays.value.filter(day => dayState(day) === 'EMPTY').length)
const hasUnreviewedDay = computed(() => !!lastReviewDay.value && calendarDays.value.some(day =>
  day.business_date <= lastReviewDay.value! && dayState(day) === 'EMPTY' && !day.no_live_review,
))
const dateProblem = computed(() => {
  if (!reviewMode.value || !absenceDate.value) return ''
  const day = dateForReview.value
  if (!day || !lastReviewDay.value || absenceDate.value > lastReviewDay.value) return '请选择项目经营期间内截至今天的业务日。'
  if (reviewMode.value !== 'revoke' && hasLiveEvidence(day)) return '该日已有实播或待归属场次，请先核对实播来源。'
  if (reviewMode.value === 'create' && day.no_live_review) return '该日已有无实播版本，请从该日期的来源明细继续操作。'
  if (absenceBaseline.value && day.no_live_review?.id !== absenceBaseline.value.id) return '该日已有新版本，请关闭后从最新记录操作。'
  return ''
})
const canReview = computed(() => fresh.value && !!reviewMode.value && !!absenceDate.value && !!absenceBasis.value.trim()
  && !dateProblem.value && !loading.value && !saving.value && !absenceSaving.value)

function resetDayHistory() {
  historyGeneration += 1
  focusedDay.value = undefined
  dayHistory.value = []
  historyLoading.value = false
  historyError.value = ''
}

function query() {
  return new URLSearchParams({ project_id: String(props.projectId), period_month: `${props.periodMonth}-01` })
}

async function load() {
  const current = ++generation
  fresh.value = false
  loading.value = true
  failure.value = ''
  resetDayHistory()
  try {
    const data = await request<Rollup>(base + '?' + query())
    if (current !== generation) return
    if (rollup.value?.rollup_token !== data.rollup_token) {
      review.value = ''
      gsvId.value = data.gsv_options.find(row => row.id === data.current_monthly_metric_id)?.id
      submitted = ''
    }
    rollup.value = data
    fresh.value = true
    return true
  } catch (error) {
    if (current === generation) failure.value = errorMessage(error)
    return false
  } finally {
    if (current === generation) loading.value = false
  }
}

function openRollup() {
  open.value = true
  rollup.value = undefined
  reviewMode.value = undefined
  absenceNotice.value = ''
  versionId.value = props.versions.length === 1 ? props.versions[0]?.value : undefined
  void load()
}

function close() {
  if (saving.value || absenceSaving.value) return
  if (reviewMode.value) { cancelAbsence(); return }
  generation += 1
  resetDayHistory()
  open.value = false
  loading.value = false
}

async function openDay(day: Day) {
  const token = ++historyGeneration
  focusedDay.value = day
  dayHistory.value = []
  historyError.value = ''
  historyLoading.value = true
  await nextTick()
  if (token !== historyGeneration) return
  dayHeading.value?.focus()
  try {
    const params = new URLSearchParams({ project_id: String(props.projectId), business_date: day.business_date })
    const response = await request<{ items: BusinessDayReview[] }>(`${reviewsEndpoint}?${params}`)
    if (token === historyGeneration) dayHistory.value = response.items
  } catch (error) {
    if (token === historyGeneration) historyError.value = errorMessage(error)
  } finally { if (token === historyGeneration) historyLoading.value = false }
}

function beginAbsence(mode: ReviewMode, record?: BusinessDayReview) {
  if (!fresh.value || loading.value || saving.value || absenceSaving.value) return
  reviewMode.value = mode
  absenceBaseline.value = record
  absenceDate.value = record?.business_date ?? ''
  absenceBasis.value = ''
  absenceFailure.value = ''
  absenceNotice.value = ''
  absenceRequest = undefined
  void nextTick(() => document.getElementById(record ? 'rollup-no-live-basis' : 'rollup-no-live-date')?.focus())
}

function cancelAbsence() {
  const dismiss = () => {
    const fromDay = !!absenceBaseline.value
    reviewMode.value = undefined
    void nextTick(() => {
      if (fromDay) dayHeading.value?.focus()
      else document.getElementById('rollup-add-no-live')?.focus()
    })
  }
  if (absenceBasis.value.trim()) {
    Modal.confirm({ title: '放弃未保存的无实播复核？', okText: '放弃', cancelText: '继续填写', onOk: dismiss })
  } else dismiss()
}

async function saveAbsence() {
  if (!canReview.value || !props.projectId || !reviewMode.value) return
  const payload = { project_id: props.projectId, business_date: absenceDate.value,
    decision_code: reviewMode.value === 'revoke' ? 'REVOKED' : 'NO_LIVE',
    basis: absenceBasis.value.trim(), supersedes_id: absenceBaseline.value?.id }
  const content = JSON.stringify(payload)
  if (absenceRequest?.content !== content) absenceRequest = { content, key: crypto.randomUUID() }
  absenceSaving.value = true
  absenceFailure.value = ''
  try {
    const record = await request<BusinessDayReview>(reviewsEndpoint, 'POST', { ...payload, request_key: absenceRequest.key })
    reviewMode.value = undefined
    absenceNotice.value = `${record.business_date} · ${record.decision_code === 'REVOKED' ? '已撤销无实播确认' : '已确认无实播'} V${record.revision_no}`
    emit('day-review-changed')
    if (await load()) {
      const day = calendarDays.value.find(item => item.business_date === record.business_date)
      if (day) await openDay(day)
    }
  } catch (error) {
    if (error instanceof ApiError && [400, 409].includes(error.status)) {
      absenceFailure.value = error.status === 409
        ? '该日已有实播或待归属场次。请核对当日状态。'
        : '请核对该日的当前复核版本、有效期间和说明。'
      await load()
    } else absenceFailure.value = errorMessage(error)
  } finally { absenceSaving.value = false }
}

async function save() {
  if (!canSave.value || !rollup.value) return
  const input = {
    project_id: props.projectId, period_month: `${props.periodMonth}-01`, project_version_id: versionId.value,
    rollup_token: rollup.value.rollup_token, gsv_source_id: chosenGsv.value?.id, review_reference: review.value.trim(),
  }
  const snapshot = JSON.stringify(input)
  if (submitted !== snapshot) {
    submitted = snapshot
    sourceKey = crypto.randomUUID()
  }
  failure.value = ''
  saving.value = true
  try {
    const result = await request<{ revision_no: number }>(base, 'POST', { ...input, source_record_key: sourceKey })
    open.value = false
    emit('saved', result.revision_no)
  } catch (error) {
    if (error instanceof ApiError && error.status === 400) {
      fresh.value = false
      failure.value = '汇总仍待核对或来源已变化。请重新查询汇总。'
    } else failure.value = errorMessage(error)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <a-button :disabled="disabled" @click="openRollup">汇总已确认实播</a-button>
  <a-modal wrap-class-name="business-dialog" :open="open" title="汇总已确认实播" :width="850" ok-text="保存汇总草稿"
    cancel-text="取消" :confirm-loading="saving" :ok-button-props="{ disabled: !canSave }"
    :mask-closable="false" :keyboard="!saving && !absenceSaving" @ok="save" @cancel="close">
    <a-alert v-if="failure" class="business-alert" type="error" show-icon role="alert" :message="failure" />
    <a-spin :spinning="loading">
      <template v-if="rollup">
        <a-alert v-if="rollup.current_rollup_requires_live_review" class="business-alert" type="warning" show-icon
          message="当前确认月报采用的实播已更正，请核对新版场次与区间后重新汇总。"
          :description="rollup.stale_live_session_ids?.length ? '原场次 ' + rollup.stale_live_session_ids.map(id => '#' + id).join('、') : undefined" />
        <p v-if="rollup.window" class="muted">
          业务日 {{ rollup.window.starts_on }} 至 {{ rollup.window.ends_on }}。并行直播间分别计入时长。
          无记录 {{ unrecordedDays }} 天，已确认无实播 {{ rollup.confirmed_no_live_days ?? 0 }} 天。
        </p>
        <dl class="business-grid rollup-totals">
          <div><dt>房间实播时长（秒）</dt><dd>{{ formatDecimal(rollup.live_duration_seconds, { empty: '待核对' }) }}</dd></div>
          <div><dt>GMV（元）</dt><dd>{{ formatDecimal(rollup.total_gmv, { empty: '待核对' }) }}</dd></div>
          <div><dt>投放消耗（元）</dt><dd>{{ formatDecimal(rollup.total_ad_spend, { empty: '待核对' }) }}</dd></div>
        </dl>
        <ul v-if="rollup.issues.length" class="rollup-issues" aria-label="汇总待核事项">
          <li v-for="issue in rollup.issues" :key="issue">{{ issues[issue] }}</li>
        </ul>
        <p v-if="rollup.unassigned_business_day_session_ids.length" class="muted">
          未归属业务日的场次 {{ rollup.unassigned_business_day_session_ids.map(id => '#' + id).join('、') }}
        </p>
        <a-alert v-if="absenceNotice" class="business-alert" type="success" show-icon role="status" :message="absenceNotice" />
        <div v-if="rollup.window" class="business-actions rollup-review-actions">
          <a-button id="rollup-add-no-live" :disabled="!hasUnreviewedDay || !fresh || !!reviewMode || saving || absenceSaving"
            @click="beginAbsence('create')">登记无实播</a-button>
          <span v-if="!hasUnreviewedDay && !reviewMode" class="muted">当前没有可首次登记的业务日。</span>
        </div>
        <section v-if="reviewMode" class="rollup-no-live-editor" aria-labelledby="rollup-no-live-heading">
          <h3 id="rollup-no-live-heading">{{ reviewTitles[reviewMode] }}</h3>
          <a-alert v-if="absenceFailure" class="business-alert" type="error" show-icon role="alert" :message="absenceFailure" />
          <a-button v-if="!fresh && !absenceSaving" :loading="loading" @click="load">重新读取当日状态</a-button>
          <a-form layout="vertical" :colon="false" :disabled="absenceSaving" @submit="saveAbsence">
            <a-form-item label="无实播业务日" html-for="rollup-no-live-date" required
              :validate-status="dateProblem ? 'error' : undefined" :help="dateProblem || undefined">
              <a-input id="rollup-no-live-date" v-model:value="absenceDate" type="date" :readonly="reviewMode !== 'create'"
                :min="rollup.window?.starts_on" :max="lastReviewDay" />
            </a-form-item>
            <a-form-item :label="reviewMode === 'revoke' ? '撤销原因' : '无实播说明'" html-for="rollup-no-live-basis" required>
              <a-textarea id="rollup-no-live-basis" v-model:value="absenceBasis" :maxlength="4000" :rows="2" />
            </a-form-item>
            <div class="business-actions">
              <a-button type="primary" html-type="submit" :disabled="!canReview" :loading="absenceSaving">{{ reviewActions[reviewMode] }}</a-button>
              <a-button :disabled="absenceSaving" @click="cancelAbsence">取消无实播登记</a-button>
            </div>
          </a-form>
        </section>
        <h2 class="rollup-heading">按业务日核对</h2>
        <div class="business-table">
          <a-table row-key="business_date" :columns="columns" :data-source="calendarDays" size="small" :scroll="{ x: 800 }"
            :pagination="false" :locale="{ emptyText: '所选月份暂无可核对的业务日。' }">
            <template #bodyCell="{ column, record, text }">
              <span v-if="['gmv', 'spend', 'seconds'].includes(column.key)">
                {{ formatDecimal(text, { empty: dayState(record) === 'EMPTY' ? '—' : '待核对' }) }}
              </span>
              <template v-else-if="column.key === 'status'">
                <a-tag v-if="dayState(record) === 'NO_LIVE'" color="success">已确认无实播</a-tag>
                <template v-else-if="dayState(record) === 'LIVE'">
                  <a-tag color="success">已确认实播</a-tag><span class="muted">覆盖完整</span>
                </template>
                <template v-else-if="dayState(record) === 'PENDING'">
                  <a-tag color="warning">待核对</a-tag>
                  <div class="muted">{{ record.issues.map((code: string) => issues[code] ?? code).join(' ') }}</div>
                </template>
                <span v-else class="muted">无记录</span>
                <div v-if="record.no_live_review?.status_code === 'STALE'" class="muted">原无实播确认已失效</div>
                <div v-else-if="record.no_live_review?.status_code === 'REVOKED'" class="muted">原无实播确认已撤销</div>
              </template>
              <a-button v-else-if="column.key === 'evidence' && (hasLiveEvidence(record) || record.no_live_review)" type="link" size="small"
                :disabled="absenceSaving" @click="openDay(record)">查看来源</a-button>
            </template>
          </a-table>
        </div>
        <section v-if="focusedDay" class="rollup-evidence" aria-label="业务日来源">
          <h3 ref="dayHeading" tabindex="-1">{{ focusedDay.business_date }} 业务日来源</h3>
          <ul v-if="focusedDay.sessions.length" class="business-list">
            <li v-for="session in focusedDay.sessions" :key="session.session_id">
              <strong>{{ session.room_name }} · 场次 #{{ session.session_id }}</strong>
              <p v-if="session.issues.length" class="muted">{{ session.issues.map(code => issues[code]).join(' ') }}</p>
              <div v-for="interval in session.intervals" :key="interval.id">
                区间 #{{ interval.id }} V{{ interval.revision_no }} · 结束读数 #{{ interval.end_capture_id }}
                <template v-if="interval.baseline_capture_id"> · 基线 #{{ interval.baseline_capture_id }}</template>
              </div>
            </li>
          </ul>
          <p v-if="focusedDay.pending_session_ids.length">待确认场次 {{ focusedDay.pending_session_ids.map(id => '#' + id).join('、') }}</p>
          <p v-if="unlistedBlockers(focusedDay).length" class="muted">
            涉及实播或待归属场次 {{ unlistedBlockers(focusedDay).map(id => '#' + id).join('、') }}
          </p>
          <a-alert v-if="historyError" class="business-alert" type="error" show-icon role="alert" :message="historyError">
            <template #action><a-button size="small" @click="focusedDay && openDay(focusedDay)">重新读取</a-button></template>
          </a-alert>
          <a-spin v-if="historyLoading" size="small" aria-label="正在读取无实播历史" />
          <section v-else-if="dayHistory.length" aria-labelledby="rollup-no-live-history">
            <h4 id="rollup-no-live-history">无实播版本历史</h4>
            <ul class="business-list">
              <li v-for="record in dayHistory" :key="record.id">
                <strong>V{{ record.revision_no }} · {{ record.decision_code === 'REVOKED' ? '撤销无实播确认' : '无实播确认' }}</strong>
                <a-tag class="day-review-tag" :color="record.status_code === 'CONFIRMED' ? 'success' : record.status_code === 'STALE' ? 'warning' : 'default'">
                  {{ reviewStatuses[record.status_code] }}
                </a-tag>
                <div>{{ record.basis }}</div>
                <div v-if="record.reviewed_at" class="muted">{{ formatDateTime(record.reviewed_at) }}</div>
                <div v-if="record.invalidated_by_session_id" class="muted">
                  后续实播 #{{ record.invalidated_by_session_id }} 使该确认失效。
                  <template v-if="record.invalidated_at"> · {{ formatDateTime(record.invalidated_at) }}</template>
                </div>
              </li>
            </ul>
            <div v-if="latestReview && reviewDay" class="business-actions">
              <a-button v-if="latestReview.status_code === 'CONFIRMED'" size="small"
                :disabled="!fresh || !!reviewMode || absenceSaving || hasLiveEvidence(reviewDay)"
                @click="beginAbsence('correct', latestReview)">更正无实播</a-button>
              <a-button v-if="latestReview.status_code === 'REVOKED' || latestReview.status_code === 'STALE' && !hasLiveEvidence(reviewDay)"
                size="small" :disabled="!fresh || !!reviewMode || absenceSaving || hasLiveEvidence(reviewDay)"
                @click="beginAbsence('reconfirm', latestReview)">重新确认无实播</a-button>
              <a-button v-if="latestReview.status_code === 'CONFIRMED' || latestReview.status_code === 'STALE'"
                size="small" :disabled="!fresh || !!reviewMode || absenceSaving"
                @click="beginAbsence('revoke', latestReview)">撤销无实播确认</a-button>
            </div>
          </section>
        </section>
        <a-form v-if="rollup.is_ready" layout="vertical" :disabled="saving || loading || !!reviewMode || absenceSaving">
          <a-form-item label="项目归属版本" html-for="rollup-project-version" required>
            <a-select id="rollup-project-version" v-model:value="versionId" aria-label="项目归属版本" :options="versions"
              :get-popup-container="popup" />
          </a-form-item>
          <a-form-item v-if="gsvSelectionRequired" label="月度 GSV 依据" html-for="rollup-gsv-source"
            :extra="chosenGsv?.gsv_confirmation_note" required>
            <a-select id="rollup-gsv-source" v-model:value="gsvId" aria-label="月度 GSV 依据" :options="gsvOptions"
              placeholder="选择本月已有确认说明的 GSV 版本" :get-popup-container="popup" />
          </a-form-item>
          <p v-if="rollup.current_gsv_requires_review" class="muted">当前 GSV 缺少确认说明，请选择已有依据的本月版本或在月度经营核对。</p>
          <p v-else-if="!gsvSelectionRequired" class="muted">本月暂无已确认的 GSV 来源，草稿保留待录入状态。</p>
          <a-form-item label="汇总核对说明" html-for="rollup-review-reference" required>
            <a-input id="rollup-review-reference" v-model:value="review" :maxlength="255" placeholder="填写所核对的实播记录或经营依据" />
          </a-form-item>
        </a-form>
      </template>
      <a-button :loading="loading" :disabled="saving || absenceSaving || !!reviewMode" @click="load">重新查询汇总</a-button>
    </a-spin>
  </a-modal>
</template>

<style scoped>
.rollup-totals { margin: 12px 0; }
.rollup-totals dt { color: var(--muted); }
.rollup-totals dd { margin: 4px 0 0; font-variant-numeric: tabular-nums; font-weight: 600; }
.rollup-heading { font-size: 16px; margin: 12px 0 8px; }
.rollup-issues, .rollup-evidence { margin: 12px 0; }
.rollup-evidence h3, .rollup-evidence h4, .rollup-no-live-editor h3 { font-size: 14px; font-weight: 600; }
.rollup-review-actions { margin: 12px 0; }
.rollup-no-live-editor { margin: 12px 0; padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.rollup-evidence, .rollup-no-live-editor { overflow-wrap: anywhere; }
.day-review-tag { margin-inline-start: 8px; }
</style>
