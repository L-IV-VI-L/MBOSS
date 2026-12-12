<script setup lang="ts">
/** 按月和任用登记明确的计薪出勤及可追溯来源。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import AttendanceImportDialog from './AttendanceImportDialog.vue'
import './records.css'

interface EmploymentOption {
  id: number; employee_id: number; name: string; employee_no: string; hired_on: string; left_on: string | null
}
interface Attendance {
  id: number; name: string; employment_id: number | null; employee_no: string | null;
  required_units: string | null; credited_units: string | null; rest_units: string | null;
  unit_code: string; revision_no: number; status_code: string; is_latest: boolean;
  source_record_key: string; source_system_code: string; source_version_key: string;
  source_line_key: string; source_reference: string | null; evidence_ids: number[]; live_evidence_needs_review: boolean
}
interface MonthContext {
  items: Attendance[]; employments: EmploymentOption[]
}
interface LiveEvidenceFact {
  session_id: number | null; session_key: string | null; project_name: string | null; room_name: string | null;
  role_code: string | null; role_name: string | null; business_date: string | null; started_at: string | null;
  ended_at: string | null; duration_seconds: number | null
  session_revision: number | null; participant_revision: number | null
}
interface LiveEvidenceOption extends LiveEvidenceFact { id: number }
interface FrozenEvidenceLine extends LiveEvidenceFact {
  id: number; line_no: number; live_participant_id: number | null; source_system_code: string;
  source_record_key: string; source_version_key: string; source_line_key: string;
  source_reference: string | null; credited_units: string | null; conversion_rule_snapshot: string | null
  live_evidence_needs_review: boolean
}
interface AttendanceEvidence {
  revision_no: number; period_month: string; status_code: string; unit_code: string;
  required_units: string | null; credited_units: string | null; rest_units: string | null; items: FrozenEvidenceLine[]
}
const context = ref<MonthContext>()
const month = ref('')
const appliedMonth = ref('')
const loading = ref(false)
const saving = ref(false)
const confirming = ref<number>()
const error = ref('')
const formError = ref('')
const notice = ref('')
const editor = ref(false)
const importMonth = ref<string>()
const evidenceOpen = ref(false)
const previous = ref<Attendance>()
const liveEvidence = ref<LiveEvidenceOption[]>([])
const previousEvidence = ref<FrozenEvidenceLine[]>([])
const evidenceCursor = ref<number | null>(null)
const evidenceLoaded = ref(false)
const evidenceLoading = ref(false)
const evidenceError = ref('')
const detailRecord = ref<Attendance>()
const detailEvidence = ref<AttendanceEvidence>()
const detailLoading = ref(false)
const detailError = ref('')
const draft = reactive({ employmentId: undefined as number | undefined, unit: 'UNRESOLVED',
  required: '', credited: '', rest: '', reference: '', reason: '', evidence: [] as number[] })
let requestId = 0
let evidenceRead = 0
let detailRead = 0
let writeKey = ''
const statuses: Record<string, string> = { CONFIRMED: '已确认', INCOMPLETE: '待补齐', DRAFT: '待确认', VOID: '已作废' }
const units = [{ value: 'UNRESOLVED', label: '待确认' }, { value: 'DAY', label: '天' },
  { value: 'HOUR', label: '小时' }, { value: 'SESSION', label: '场' }]
const maxEvidencePerVersion = 50
const evidenceReviewMessage = '出勤采用的实播场次或参与段已更正，请重新选择当前确认的实播证据。'
const columns = [{ title: '员工及任用工号', key: 'person', width: 180 }, { title: '单位', key: 'unit', width: 80 },
  { title: '应出勤', dataIndex: 'required_units', key: 'required', width: 95 },
  { title: '计薪出勤', dataIndex: 'credited_units', key: 'credited', width: 95 },
  { title: '休息量', dataIndex: 'rest_units', key: 'rest', width: 95 },
  { title: '来源', key: 'source', width: 168 }, { title: '状态', key: 'status', width: 120 },
  { title: '操作', key: 'actions', width: 220 }]
const employment = computed(() => context.value?.employments.find(item => item.id === draft.employmentId))
const scopeMatches = computed(() => !!context.value && appliedMonth.value === month.value)
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function evidenceLabel(id: number, fact?: LiveEvidenceFact) {
  return fact?.business_date ? `${fact.business_date} · ${fact.room_name ?? '直播间待补齐'} · ${fact.role_name ?? fact.role_code ?? '角色待补齐'} · #${id}`
    : `实播参与 #${id}（原版本）`
}

const liveById = computed(() => new Map(liveEvidence.value.map(row => [row.id, row])))
const previousById = computed(() => new Map(previousEvidence.value.map(row => [row.live_participant_id, row])))
const staleDraftEvidence = ref(new Set<number>())
const selectedEvidence = computed(() => draft.evidence.map(id => {
  const current = liveById.value.get(id)
  const prior = previousById.value.get(id)
  const fact = current ?? prior
  return { value: id, label: evidenceLabel(id, fact), fact, previous: !current,
    stale: !!prior?.live_evidence_needs_review || staleDraftEvidence.value.has(id) }
}))
const evidenceOptions = computed(() => [
  ...liveEvidence.value.map(fact => ({ value: fact.id, label: evidenceLabel(fact.id, fact), fact, previous: false })),
  ...selectedEvidence.value.filter(row => row.previous && !row.stale),
])
const evidencePlaceholder = computed(() => {
  if (!employment.value) return '先选择员工及计薪任用'
  if (evidenceLoading.value && !evidenceLoaded.value) return '正在读取该任用的实播证据'
  return '选择业务日、直播间和角色'
})
const showMoreEvidence = computed(() => !!employment.value && (evidenceCursor.value !== null || !!evidenceError.value))
const evidenceDetailUrl = (id: number) => `/api/preview/attendance/${id}/evidence/`
const unitLabel = (code: string) => units.find(item => item.value === code)?.label ?? code
// 接口按北京时间返回带偏移的时刻，界面只调整分隔符并保留偏移。

function changeEmployment(value: unknown) {
  const id = typeof value === 'number' ? value : undefined
  if (id === draft.employmentId) return
  draft.evidence = []
  staleDraftEvidence.value = new Set()
  draft.employmentId = id
}

/** 只读取当前任用和业务月的一页，避免慢请求写回已切换的任用。 */
async function loadEvidenceOptions() {
  const id = draft.employmentId
  const period = appliedMonth.value
  if (!editor.value || !scopeMatches.value || !id || evidenceLoading.value ||
      (evidenceLoaded.value && evidenceCursor.value === null)) return
  const generation = evidenceRead
  const stillCurrent = () => generation === evidenceRead && editor.value && scopeMatches.value &&
    id === draft.employmentId && period === appliedMonth.value
  const query = new URLSearchParams({ period_month: period + '-01', employment_id: String(id) })
  if (evidenceCursor.value !== null) query.set('cursor', String(evidenceCursor.value))
  evidenceLoading.value = true
  evidenceError.value = ''
  try {
    const page = await request<{ items: LiveEvidenceOption[]; next_cursor: number | null }>(`/api/preview/attendance/evidence-options/?${query}`)
    if (!stillCurrent()) return
    liveEvidence.value = [...liveEvidence.value, ...page.items.filter(row => !liveById.value.has(row.id))]
    evidenceCursor.value = page.next_cursor
    evidenceLoaded.value = true
  } catch (failure) {
    if (stillCurrent()) evidenceError.value = errorMessage(failure)
  } finally {
    if (stillCurrent()) evidenceLoading.value = false
  }
}

watch([editor, () => draft.employmentId, appliedMonth, scopeMatches], () => {
  const generation = ++evidenceRead
  liveEvidence.value = []
  previousEvidence.value = []
  evidenceCursor.value = null
  evidenceLoaded.value = false
  evidenceLoading.value = false
  evidenceError.value = ''
  if (!editor.value || !draft.employmentId || !scopeMatches.value) return
  void loadEvidenceOptions()
  const record = previous.value
  if (record && draft.evidence.length) {
    // 更正时先用原版本的冻结值补齐已选标签，候选仍按当前任用分页读取。
    void request<AttendanceEvidence>(evidenceDetailUrl(record.id)).then(detail => {
      if (generation === evidenceRead && editor.value && previous.value?.id === record.id) {
        previousEvidence.value = detail.items
        if (detail.items.some(item => item.live_evidence_needs_review)) formError.value = evidenceReviewMessage
      }
    }).catch(() => {
      // 仍保留原参与段编号，已加载候选可随时补齐其名称。
    })
  }
})

async function viewEvidence(record: Attendance) {
  const generation = ++detailRead
  detailRecord.value = record
  detailEvidence.value = undefined
  detailLoading.value = true
  detailError.value = ''
  try {
    const detail = await request<AttendanceEvidence>(evidenceDetailUrl(record.id))
    if (generation === detailRead) detailEvidence.value = detail
  } catch (failure) {
    if (generation === detailRead) detailError.value = errorMessage(failure)
  } finally {
    if (generation === detailRead) detailLoading.value = false
  }
}

function closeEvidence() {
  detailRead += 1
  detailRecord.value = undefined
  detailEvidence.value = undefined
}

async function reload() {
  if (!month.value) return
  const id = ++requestId
  const selected = month.value
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ period_month: `${selected}-01` })
    const result = await request<MonthContext>(`/api/preview/attendance/?${query}`)
    if (id === requestId) { context.value = result; appliedMonth.value = selected }
  } catch (failure) {
    if (id === requestId) error.value = errorMessage(failure)
  } finally { if (id === requestId) loading.value = false }
}

onMounted(async () => {
  try {
    const master = await request<{ target_month: string }>('/api/preview/options/')
    month.value = master.target_month.slice(0, 7)
    await reload()
  } catch (failure) { error.value = errorMessage(failure) }
})

function open(record?: Attendance) {
  if (!scopeMatches.value) return
  previous.value = record
  staleDraftEvidence.value = new Set()
  Object.assign(draft, { employmentId: record?.employment_id ?? undefined, unit: record?.unit_code ?? 'UNRESOLVED',
    required: record?.required_units ?? '', credited: record?.credited_units ?? '', rest: record?.rest_units ?? '',
    reference: record?.source_reference ?? '', reason: '', evidence: [...(record?.evidence_ids ?? [])] })
  formError.value = record?.live_evidence_needs_review ? evidenceReviewMessage : ''
  notice.value = ''
  writeKey = crypto.randomUUID()
  evidenceOpen.value = false
  editor.value = true
}

async function save() {
  if (saving.value || !scopeMatches.value) return
  if (!employment.value || (previous.value && !draft.reason.trim())) {
    formError.value = '请选择计薪任用，并填写更正原因。'
    return
  }
  if (draft.evidence.length > maxEvidencePerVersion) {
    formError.value = `每版出勤最多采用 ${maxEvidencePerVersion} 条实播证据，请移除多余选项。`
    return
  }
  if (selectedEvidence.value.some(item => item.stale)) {
    formError.value = evidenceReviewMessage
    return
  }
  formError.value = ''
  saving.value = true
  try {
    const result = await request<{ attendance_validation?: string; stale_live_participant_ids?: number[] }>('/api/preview/attendance/', 'POST', {
      employee_id: employment.value.employee_id, employment_id: employment.value.id, period_month: `${appliedMonth.value}-01`,
      unit_code: draft.unit, required_units: draft.required.trim() || undefined, credited_units: draft.credited.trim() || undefined,
      rest_units: draft.rest.trim() || undefined, source_reference: draft.reference.trim() || undefined,
      source_record_key: previous.value?.source_record_key ?? writeKey, source_version_key: writeKey,
      supersedes_id: previous.value?.id, adjustment_reason: draft.reason.trim() || undefined, evidence_ids: draft.evidence,
    })
    if (result.attendance_validation) {
      formError.value = evidenceReviewMessage
      staleDraftEvidence.value = new Set(result.stale_live_participant_ids ?? [])
      evidenceRead += 1
      liveEvidence.value = []
      evidenceCursor.value = null
      evidenceLoaded.value = false
      evidenceLoading.value = false
      void loadEvidenceOptions()
      return
    }
    editor.value = false
    notice.value = '出勤版本已保存。'
    await reload()
  } catch (failure) { formError.value = errorMessage(failure) }
  finally { saving.value = false }
}

async function confirm(record: Attendance) {
  if (confirming.value || !scopeMatches.value) return
  confirming.value = record.id
  notice.value = ''
  error.value = ''
  try {
    const result = await request<{ attendance_validation?: string }>(`/api/preview/attendance/${record.id}/confirm/`, 'POST', {})
    if (result.attendance_validation) {
      error.value = evidenceReviewMessage
      await reload()
      error.value = evidenceReviewMessage
      return
    }
    notice.value = '出勤已确认，保留采用的任用和来源版本。'
    await reload()
  } catch (failure) { error.value = errorMessage(failure) }
  finally { confirming.value = undefined }
}

function openImport() {
  if (!scopeMatches.value) return
  notice.value = ''
  importMonth.value = appliedMonth.value + '-01'
}

async function imported() {
  notice.value = '批量出勤已提交，可在月度列表中复核确认。'
  await reload()
}
</script>

<template>
  <div class="page-heading"><h1>月度出勤</h1></div>
  <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error" />
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-form class="business-panel business-row" layout="vertical" @submit="reload">
    <a-form-item label="出勤月份" html-for="attendance-month"><a-input id="attendance-month" v-model:value="month" type="month" /></a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :loading="loading">查询出勤</a-button>
  </a-form>
  <section class="business-panel business-table" aria-label="出勤版本">
    <div class="business-actions">
      <a-button type="primary" :disabled="!scopeMatches || !context?.employments.length" @click="open()">登记出勤</a-button>
      <a-button :disabled="!scopeMatches || loading" @click="openImport">批量导入出勤</a-button>
    </div>
    <p v-if="scopeMatches && !context?.employments.length" class="muted">本月没有已确认的任用，请先核对花名册。</p>
    <a-table row-key="id" :columns="columns" :data-source="context?.items ?? []" :loading="loading" :pagination="false" :scroll="{ x: 1060 }"
      :locale="{ emptyText: '本月暂无出勤记录' }">
      <template #bodyCell="{ column, record, text }">
        <template v-if="column.key === 'person'">{{ record.name }}<br><span class="muted">{{ record.employee_no ?? '任用待补齐' }}</span></template>
        <template v-else-if="column.key === 'unit'">{{ units.find(item => item.value === record.unit_code)?.label ?? record.unit_code }}</template>
        <template v-else-if="['required', 'credited', 'rest'].includes(column.key)">{{ text ?? '待补齐' }}</template>
        <template v-else-if="column.key === 'source'">
          <template v-if="record.source_system_code === 'IMPORT'">
            {{ record.source_reference ?? '标准 CSV' }}<br>
            <span class="muted">{{ record.source_record_key }} · {{ record.source_version_key }} · {{ record.source_line_key }}</span>
          </template>
          <template v-else>{{ record.source_reference ?? '手工登记' }}<br><span class="muted">{{ record.evidence_ids.length }} 条实播证据</span></template>
        </template>
        <template v-else-if="column.key === 'status'">
          <a-tag :color="record.status_code === 'CONFIRMED' ? 'success' : 'default'">{{ statuses[record.status_code] }} · V{{ record.revision_no }}</a-tag>
          <div v-if="record.live_evidence_needs_review" class="muted">实播依据待复核</div>
        </template>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button size="small" type="link" @click="viewEvidence(record)">查看出勤依据</a-button>
          <a-button v-if="record.is_latest" size="small" type="link" :disabled="!scopeMatches" @click="open(record)">更正</a-button>
          <a-popconfirm v-if="record.is_latest && record.status_code === 'DRAFT'" title="确认此出勤版本？" ok-text="确认" cancel-text="返回" @confirm="confirm(record)">
            <a-button size="small" type="link" :disabled="!scopeMatches || record.live_evidence_needs_review" :loading="confirming === record.id">确认出勤</a-button>
          </a-popconfirm>
        </div>
      </template>
    </a-table>
  </section>
  <a-modal wrap-class-name="business-dialog" :open="editor" :title="previous ? '更正出勤' : '登记出勤'" ok-text="保存出勤" :confirm-loading="saving" :mask-closable="false"
    :keyboard="!saving && !evidenceOpen" :width="600" @ok="save" @cancel="!saving && (editor = false)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <a-form layout="vertical" :disabled="saving" @submit="save">
      <a-form-item label="员工及计薪任用" html-for="attendance-employment" required>
        <a-select id="attendance-employment" :value="draft.employmentId" aria-label="员工及计薪任用" show-search option-filter-prop="label"
          :options="(context?.employments ?? []).map(item => ({ value: item.id, label: `${item.name} · ${item.employee_no}` }))"
          :disabled="!!previous?.employment_id" :get-popup-container="popupContainer" placeholder="选择员工的本月任用" @update:value="changeEmployment" />
      </a-form-item>
      <div class="business-grid">
        <a-form-item label="出勤单位" html-for="attendance-unit"><a-select id="attendance-unit" v-model:value="draft.unit" aria-label="出勤单位" :options="units" :get-popup-container="popupContainer" /></a-form-item>
        <a-form-item label="应出勤" html-for="attendance-required"><a-input id="attendance-required" v-model:value="draft.required" inputmode="decimal" placeholder="录入已核对的应出勤量" /></a-form-item>
        <a-form-item label="计薪出勤" html-for="attendance-credited"><a-input id="attendance-credited" v-model:value="draft.credited" inputmode="decimal" placeholder="录入已核对的计薪出勤量" /></a-form-item>
        <a-form-item label="休息量" html-for="attendance-rest"><a-input id="attendance-rest" v-model:value="draft.rest" inputmode="decimal" placeholder="可留空" /></a-form-item>
      </div>
      <a-form-item label="实播参与证据" html-for="attendance-evidence"
        :extra="`按所选任用和出勤月核对已确认的参与段，每版最多 ${maxEvidencePerVersion} 条。计薪出勤另行填写。`">
        <a-select id="attendance-evidence" v-model:value="draft.evidence" aria-label="实播参与证据" mode="multiple" show-search option-filter-prop="label"
          :disabled="!employment || (!evidenceLoaded && evidenceLoading)" :loading="evidenceLoading" :options="evidenceOptions"
          :get-popup-container="popupContainer" :placeholder="evidencePlaceholder" :virtual="false" :max-tag-count="2" :max-tag-text-length="30"
          :not-found-content="evidenceError ? '请重试读取实播证据' : '暂无匹配的已加载证据'"
          @dropdown-visible-change="evidenceOpen = $event">
          <template #option="{ label, fact, previous: fromPrevious }">
            <div class="attendance-evidence-option">
              <strong>{{ label }}</strong>
              <div v-if="fact" class="muted">
                {{ fact.project_name ?? '品牌待补齐' }}<template v-if="fact.duration_seconds !== null"> · {{ fact.duration_seconds }} 秒</template>
              </div>
              <div v-if="fact?.started_at" class="muted">开始（北京时间）{{ formatDateTime(fact.started_at) }}</div>
              <div v-if="fact?.ended_at" class="muted">结束（北京时间）{{ formatDateTime(fact.ended_at) }}</div>
              <div v-if="fromPrevious" class="muted">原出勤版本已选</div>
            </div>
          </template>
        </a-select>
        <p v-if="evidenceLoading && !evidenceLoaded" class="muted attendance-evidence-message" role="status">正在读取该任用的实播证据。</p>
        <p v-if="evidenceLoaded && !liveEvidence.length" class="muted attendance-evidence-message">该任用在本出勤月暂无已确认实播证据。</p>
        <p v-if="evidenceError" class="attendance-evidence-message" role="alert">{{ evidenceError }}</p>
        <a-button v-if="showMoreEvidence" class="attendance-evidence-more" :disabled="saving" :loading="evidenceLoading" @click="loadEvidenceOptions">
          {{ evidenceError ? '重试读取实播证据' : '加载更多实播证据' }}
        </a-button>
      </a-form-item>
      <section v-if="selectedEvidence.length" class="attendance-evidence-section" aria-label="已选实播证据">
        <h3>已选实播证据（{{ selectedEvidence.length }}）</h3>
        <ul class="business-list">
          <li v-for="selected in selectedEvidence" :key="selected.value">
            <div class="attendance-selected-evidence">
              <div><strong>{{ selected.label }}</strong><span v-if="selected.stale" class="muted"> · 实播已更正，请移除</span>
                <span v-else-if="selected.previous" class="muted"> · 原出勤版本已选</span></div>
              <a-button size="small" type="link" :aria-label="`移除 ${selected.label}`"
                @click="draft.evidence = draft.evidence.filter(id => id !== selected.value)">移除</a-button>
            </div>
            <div v-if="selected.fact" class="muted">
              {{ selected.fact.project_name ?? '品牌待补齐' }}
              <template v-if="selected.fact.duration_seconds !== null"> · 实际参与 {{ selected.fact.duration_seconds }} 秒</template>
            </div>
            <dl v-if="selected.fact?.started_at || selected.fact?.ended_at" class="attendance-evidence-values">
              <div><dt>实际参与开始（北京时间）</dt><dd>{{ formatDateTime(selected.fact?.started_at) }}</dd></div>
              <div><dt>实际参与结束（北京时间）</dt><dd>{{ formatDateTime(selected.fact?.ended_at) }}</dd></div>
            </dl>
          </li>
        </ul>
      </section>
      <a-form-item label="来源说明" html-for="attendance-reference"><a-input id="attendance-reference" v-model:value="draft.reference" :maxlength="255" placeholder="例如出勤台账名称或单据编号" /></a-form-item>
      <a-form-item v-if="previous" label="更正原因" html-for="attendance-reason" required><a-textarea id="attendance-reason" v-model:value="draft.reason" :rows="2" :maxlength="2000" /></a-form-item>
    </a-form>
  </a-modal>
  <a-modal wrap-class-name="business-dialog" :open="!!detailRecord" title="出勤依据" :width="640" :footer="null" @cancel="closeEvidence">
    <p v-if="detailLoading" class="muted" role="status">正在读取该出勤版本的依据。</p>
    <template v-if="detailError && detailRecord">
      <a-alert class="business-alert" type="error" show-icon role="alert" :message="detailError" />
      <a-button @click="viewEvidence(detailRecord)">重试读取出勤依据</a-button>
    </template>
    <template v-if="detailEvidence && detailRecord">
      <a-descriptions :column="1" size="small" class="attendance-evidence-overview">
        <a-descriptions-item label="员工及任用">{{ detailRecord.name }} · {{ detailRecord.employee_no ?? '任用待补齐' }}</a-descriptions-item>
        <a-descriptions-item label="出勤业务月">{{ detailEvidence.period_month.slice(0, 7) }}</a-descriptions-item>
        <a-descriptions-item label="出勤版本">V{{ detailEvidence.revision_no }} · {{ statuses[detailEvidence.status_code] }}</a-descriptions-item>
      </a-descriptions>
      <section class="attendance-evidence-section" aria-label="已登记出勤量">
        <h3>已登记出勤量</h3>
        <dl class="attendance-evidence-values">
          <div><dt>出勤单位</dt><dd>{{ unitLabel(detailEvidence.unit_code) }}</dd></div>
          <div><dt>应出勤</dt><dd>{{ detailEvidence.required_units ?? '待补齐' }}</dd></div>
          <div><dt>计薪出勤</dt><dd>{{ detailEvidence.credited_units ?? '待补齐' }}</dd></div>
          <div><dt>休息量</dt><dd>{{ detailEvidence.rest_units ?? '—' }}</dd></div>
        </dl>
        <p v-if="detailRecord.source_reference" class="muted">来源说明 {{ detailRecord.source_reference }}</p>
      </section>
      <section class="attendance-evidence-section" aria-label="保存时的实播与来源依据">
        <h3>保存时的实播与来源依据</h3>
        <p v-if="!detailEvidence.items.length" class="muted">该出勤版本未登记依据。</p>
        <ul v-else class="business-list">
          <li v-for="line in detailEvidence.items" :key="line.id">
            <strong v-if="line.live_participant_id">{{ evidenceLabel(line.live_participant_id, line) }}</strong>
            <strong v-else>来源依据第 {{ line.line_no }} 行</strong>
            <div v-if="line.live_evidence_needs_review" class="muted">实播已更正 · 原采用依据</div>
            <div v-if="line.project_name || line.session_key" class="muted">
              {{ line.project_name }}<template v-if="line.session_key">{{ line.project_name ? ' · ' : '' }}场次 {{ line.session_key }}</template>
              <template v-if="line.session_revision"> · 场次 V{{ line.session_revision }} · 参与段 V{{ line.participant_revision }}</template>
            </div>
            <dl class="attendance-evidence-values">
              <div v-if="!line.live_participant_id && line.business_date"><dt>业务归属日</dt><dd>{{ line.business_date }}</dd></div>
              <div v-if="line.started_at"><dt>实际参与开始（北京时间）</dt><dd>{{ formatDateTime(line.started_at) }}</dd></div>
              <div v-if="line.ended_at"><dt>实际参与结束（北京时间）</dt><dd>{{ formatDateTime(line.ended_at) }}</dd></div>
              <div v-if="line.duration_seconds !== null"><dt>实际参与时长</dt><dd>{{ line.duration_seconds }} 秒</dd></div>
              <div v-if="line.credited_units !== null"><dt>本行核定出勤</dt><dd>{{ line.credited_units }}</dd></div>
              <div v-if="line.conversion_rule_snapshot"><dt>已登记换算依据</dt><dd>{{ line.conversion_rule_snapshot }}</dd></div>
              <div><dt>来源系统</dt><dd>{{ line.source_system_code }}</dd></div>
              <div><dt>来源记录</dt><dd>{{ line.source_record_key }} · {{ line.source_version_key }} · {{ line.source_line_key }}</dd></div>
              <div v-if="line.source_reference"><dt>证据来源说明</dt><dd>{{ line.source_reference }}</dd></div>
            </dl>
          </li>
        </ul>
      </section>
    </template>
  </a-modal>
  <AttendanceImportDialog v-if="importMonth" :period-month="importMonth" @close="importMonth = undefined" @imported="imported" />
</template>

<style scoped>
.attendance-evidence-option { min-width: 0; white-space: normal; overflow-wrap: anywhere; }
.attendance-evidence-message { margin: 4px 0 0; }
.attendance-evidence-more { margin: 8px 0 0; }
.attendance-evidence-overview,
.attendance-evidence-section { overflow-wrap: anywhere; }
.attendance-evidence-section { margin: 12px 0; padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.attendance-evidence-section h3 { margin: 0 0 4px; font-size: 15px; font-weight: 600; }
.attendance-evidence-section p, .attendance-evidence-section ul { margin: 4px 0 0; }
.attendance-evidence-section li:last-child { border-bottom: 0; }
.attendance-selected-evidence { display: flex; justify-content: space-between; align-items: start; gap: 8px; }
.attendance-evidence-values { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 12px; margin: 4px 0 0; }
.attendance-evidence-values dt { color: var(--muted); }
.attendance-evidence-values dd { margin: 0; font-variant-numeric: tabular-nums; }
@media (max-width: 600px) {
  .attendance-evidence-more { min-height: 44px; }
  .attendance-evidence-values { grid-template-columns: minmax(0, 1fr); }
}
</style>
