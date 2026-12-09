<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 按实播场次联动参与人、来源读数、经营区间和个人归因。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import CsvColumnMapping, { type CsvColumn, type CsvMapping, type CsvMappingField } from './CsvColumnMapping.vue'
import FunnelSourcesPanel from './FunnelSourcesPanel.vue'
import LiveReferenceReview, { type LiveReferenceScope } from './LiveReferenceReview.vue'
import LiveFactRevision, { type LiveRevisionScope } from './LiveFactRevision.vue'
import WorkbookImportSource, { type WorkbookMappingSource } from './WorkbookImportSource.vue'
import './records.css'

interface Named { id: number; name: string }
interface Line { id: number; label: string; status_code: string; can_confirm?: boolean }
interface LiveLine extends Line {
  revision_no: number; is_current: boolean; can_revise: boolean; correction_reason: string | null
}
interface Session extends LiveLine {
  room_id: number
  business_date: string | null
  actual_start_at?: string
  actual_end_at?: string | null
}
interface Participant extends LiveLine {
  session_id: number; employee_id: number; role_code?: string; member_id: number | null
  joined_at: string; left_at: string | null; performance_share: string | null
}
interface Capture extends Line {
  session_id: number | null
  room_id: number
  business_date: string | null
  participant_id: number | null
  scope_code: string
  reading_kind_code: string
  source_system_code: string
  source_record_key: string
  source_line_key: string
  series_key: string | null
  captured_at: string
  coverage_start_at: string | null
  coverage_end_at: string | null
  can_correct: boolean
  is_current: boolean
  gsv: string | null
  gmv: string | null
  ad_spend: string | null
}
interface Interval extends Line {
  session_id: number
  metric_key: string
  interval_start_at?: string
  interval_end_at?: string
  gsv: string | null
  gmv: string | null
  roi: string | null
  roi_source_reference: string | null
  end_capture_id: number
  baseline_capture_id: number | null
  is_latest: boolean
  is_current: boolean
}
interface Attribution extends Line {
  participant_id: number; session_id: number; metric_key: string; session_metric_id: number
  method: string; gsv: string | null; gmv_input: string | null; ad_spend_input: string | null
  attribution_note: string | null; gsv_source_id: number | null; is_latest: boolean
}
type Review =
  | { kind: 'captures'; record: Capture | null }
  | { kind: 'metrics'; record: Interval | null }
  | { kind: 'attributions'; record: Attribution | null }
type ReviewRow = Review & { affected_id: number; affected_label: string; reason: string }
interface SessionChoices { session: Session; captures: Capture[]; metrics: Interval[]; participants: Participant[] }
interface OperatingData {
  rooms: Named[]
  members: (Named & { room_id: number; employee_id: number; role_code: string; role_name: string })[]
  shifts: { id: number; room_id: number; label: string }[]
  sessions: Session[]
  participants: Participant[]
  captures: Capture[]
  metrics: Interval[]
  attributions: Attribution[]
  reviews: ReviewRow[]
}
type Mode = 'sessions' | 'participants' | 'captures' | 'metrics' | 'attributions'
interface ImportTemplate { csv: string; max_rows: number; max_bytes: number }
interface ImportRow {
  line: number; source_record_key: string; outcome: 'NEW' | 'EXISTING' | 'ERROR'
  status_code?: string; session_id?: number; live_participant_id?: number | null
  project_room_id?: number; business_date?: string
  mapped_values?: { gmv: string | null; gsv: string | null; ad_spend: string | null }
  errors: { field: string | null; message: string }[]
}
interface ImportReport { rows: ImportRow[]; errors: string[]; committed: boolean; new_count: number; preview_token?: string | null }
interface ImportColumns { columns: CsvColumn[]; errors?: string[] }

const sections = [
  { key: 'sessions', label: '实播场次', action: '记录实播', empty: '当前项目暂无实播场次。' },
  { key: 'participants', label: '实际参与', action: '添加实际参与', empty: '当前项目暂无实际参与记录。' },
  { key: 'captures', label: '经营读数', action: '登记经营读数', empty: '当前项目暂无来源读数。' },
  { key: 'metrics', label: '经营区间', action: '生成经营区间', empty: '当前项目暂无经营区间。' },
  { key: 'attributions', label: '个人归因', action: '登记个人归因', empty: '当前项目暂无个人归因。' },
] as const
const statuses: Record<string, string> = {
  DRAFT: '草稿', CONFIRMED: '已确认', INCOMPLETE: '待补齐', VOID: '已作废',
}
const readingKinds = [
  { value: 'INTERVAL', label: '区间读数' },
  { value: 'CUMULATIVE', label: '累计读数' },
  { value: 'SNAPSHOT', label: '时点读数' },
  { value: 'UNRESOLVED', label: '口径待核对' },
]
const captureScopes = [
  { value: 'SESSION', label: '实播场次' },
  { value: 'ROOM_DAY', label: '直播间业务日' },
]
const reviewReasons: Record<string, string> = {
  LIVE_FACT_SUPERSEDED: '实播依据已更正，请从当前场次或参与段重新登记',
  MISSING_BASELINE: '缺少累计基线', COUNTER_RESET: '累计读数回退',
  MISSING_SOURCE_VALUES: '缺少来源指标', UNRESOLVED_READING: '读数口径待核对',
  UNRESOLVED_ATTRIBUTION: '归因口径待核对', SOURCE_SUPERSEDED: '上游已确认版本发生更正',
}
const reviewActions = { captures: '更正读数', metrics: '更正经营区间', attributions: '更正个人归因' }
const reviewColumns = [
  { key: 'affected', title: '受影响记录', dataIndex: 'affected_label' },
  { key: 'reason', title: '待复核原因', width: 210 },
  { key: 'actions', title: '操作', width: 245 },
]
const attributionMethods = [
  { value: 'MANUAL', label: '人工归因' },
  { value: 'HOST_SHARE', label: '按主播实际份额' },
  { value: 'UNRESOLVED', label: '待确认' },
]
const timeFields: Partial<Record<Mode, { start: string; end: string }>> = {
  sessions: { start: '实际上播', end: '实际下播' },
  participants: { start: '参与开始', end: '参与结束' },
  captures: { start: '覆盖开始', end: '覆盖结束' },
  metrics: { start: '区间开始', end: '区间结束' },
}
const columns = [
  { key: 'record', dataIndex: 'label', title: '记录' },
  { key: 'status', dataIndex: 'status_code', title: '状态', width: 118 },
]
const amountColumns = [
  { key: 'gmv', dataIndex: 'gmv', title: 'GMV（元）', width: 145 },
  { key: 'gsv', dataIndex: 'gsv', title: 'GSV（元）', width: 145 },
]
const actionColumn = { key: 'actions', title: '操作', width: 105 }
const collections: Record<Mode, string> = {
  sessions: 'live-sessions',
  participants: 'live-participants',
  captures: 'metric-captures',
  metrics: 'session-metrics',
  attributions: 'performance-attributions',
}
const captureImportPath = '/api/preview/metric-capture-import/'
const mappingFields: CsvMappingField[] = [
  { key: 'session_id', label: '实播场次', required: true, allowFixed: true },
  { key: 'live_participant_id', label: '实际参与段', hint: '留空时登记场次读数。' },
  { key: 'reading_kind_code', label: '读数类型', required: true, allowFixed: true },
  { key: 'captured_at', label: '读取时刻', required: true, allowFixed: true },
  { key: 'source_record_key', label: '来源记录编号', required: true, allowFixed: true },
  { key: 'source_version_key', label: '来源版本编号', required: true, allowFixed: true },
  { key: 'source_line_key', label: '来源行编号', hint: '同一来源记录的多行须映射可复核的原始行编号。' },
  { key: 'series_key', label: '累计序列编号', allowFixed: true },
  { key: 'coverage_start_at', label: '覆盖开始', allowFixed: true },
  { key: 'coverage_end_at', label: '覆盖结束', allowFixed: true },
  { key: 'gmv', label: 'GMV（元）' },
  { key: 'gsv', label: 'GSV（元）' },
  { key: 'ad_spend', label: '投放消耗（元）' },
]
const roomDayMappingFields: CsvMappingField[] = [
  { key: 'project_room_id', label: '直播间关联', required: true, allowFixed: true },
  { key: 'business_date', label: '读数业务日', required: true, allowFixed: true },
]
const fixedTimes = new Set(['captured_at', 'coverage_start_at', 'coverage_end_at'])
const fixedTextLimits: Record<string, number> = { source_record_key: 128, source_version_key: 64, series_key: 128 }

const projects = ref<Named[]>([])
const projectId = ref<number>()
const today = ref('')
const activeTab = ref<Mode | 'reviews' | 'funnel'>('sessions')
const referenceScope = ref<LiveReferenceScope>()
const revisionScope = ref<LiveRevisionScope>()
const data = ref<OperatingData>()
const loading = ref(true)
const saving = ref(false)
const loadError = ref('')
const formError = ref('')
const notice = ref('')
const mode = ref<Mode>()
const confirming = ref<{ key: Mode; line: Line }>()
const importOpen = ref(false)
const importTemplate = ref<ImportTemplate>()
const templateLoading = ref(false)
const importAction = ref<'file' | 'columns' | 'preflight' | 'commit'>()
const importFormat = ref<'STANDARD' | 'MAPPED' | 'XLSX'>('STANDARD')
const importScope = ref<'SESSION' | 'ROOM_DAY'>('SESSION')
const csvContent = ref('')
const csvColumns = ref<CsvColumn[]>([])
const workbookSource = ref<WorkbookMappingSource>()
const columnMapping = ref<CsvMapping>({})
const validatedImport = ref<number>()
const importReport = ref<ImportReport>()
const importError = ref('')
const importSessionId = ref<number>()
const importRoomId = ref<number>()
const copied = ref('')
const sessionChoices = ref<SessionChoices>()
const choicesLoading = ref(false)
const captureRevision = ref<Capture>()
const attributionRevision = ref<Attribution>()
let loadRequest = 0
let choiceRequest = 0
let sessionKey = ''
let importGeneration = 0

function emptyDraft() {
  return {
    roomId: undefined as number | undefined,
    shiftId: undefined as number | undefined,
    sessionId: undefined as number | undefined,
    memberId: undefined as number | undefined,
    participantId: undefined as number | undefined,
    endCaptureId: undefined as number | undefined,
    baselineCaptureId: undefined as number | undefined,
    metricId: undefined as number | undefined,
    metricSupersedesId: undefined as number | undefined,
    gsvSourceId: undefined as number | undefined,
    businessDate: today.value,
    captureScope: 'SESSION',
    start: '',
    end: '',
    readingAt: '',
    recordKey: '',
    versionKey: '1',
    seriesKey: '',
    readingKind: 'INTERVAL',
    attributionMethod: 'MANUAL',
    gmv: '',
    gsv: '',
    adSpend: '',
    share: '',
    note: '',
    intervalRoi: '',
    roiSource: '',
    correctionReason: '',
    confirm: true,
  }
}

const draft = reactive(emptyDraft())
const selectedSession = computed(() => sessionChoices.value?.session.id === draft.sessionId
  ? sessionChoices.value?.session : data.value?.sessions.find(item => item.id === draft.sessionId))
const editCaptures = computed(() => sessionChoices.value?.captures ?? data.value?.captures ?? [])
const editMetrics = computed(() => sessionChoices.value?.metrics ?? data.value?.metrics ?? [])
const editParticipants = computed(() => sessionChoices.value?.participants ?? data.value?.participants ?? [])
const selectedParticipant = computed(() => editParticipants.value.find(item => item.id === draft.participantId))
const selectedMember = computed(() => data.value?.members.find(item => item.id === draft.memberId))
const endCapture = computed(() => editCaptures.value.find(item => item.id === draft.endCaptureId))
const baselineCapture = computed(() => editCaptures.value.find(item => item.id === draft.baselineCaptureId))
const selectedMetric = computed(() => editMetrics.value.find(item => item.id === draft.metricId))
const confirmedSessions = computed(() => data.value?.sessions.filter(item => item.is_current) ?? [])
const importSession = computed(() => confirmedSessions.value.find(item => item.id === importSessionId.value))
const importParticipants = computed(() => data.value?.participants.filter(item =>
  item.session_id === importSessionId.value && item.is_current,
) ?? [])
const mappedSessionId = computed(() => mappingValue(columnMapping.value, 'session_id'))
const fixedSessionOptions = computed(() => confirmedSessions.value.map(item => ({ label: item.label, value: String(item.id) })))
const fixedParticipantOptions = computed(() => (data.value?.participants ?? []).filter(item =>
  String(item.session_id) === mappedSessionId.value && item.is_current,
).map(item => ({ label: item.label, value: String(item.id) })))
const fixedRoomOptions = computed(() => (data.value?.rooms ?? []).map(room => ({ value: String(room.id), label: room.name })))
const captureMappingFields = computed(() => importScope.value === 'ROOM_DAY'
  ? [...roomDayMappingFields, ...mappingFields.slice(2)]
  : mappingFields.map(field => field.key === 'live_participant_id'
    ? { ...field, allowFixed: !!mappedSessionId.value && !!fixedParticipantOptions.value.length } : field))
const workbookImport = computed(() => importFormat.value === 'XLSX')
const mappingColumns = computed(() => workbookImport.value ? workbookSource.value?.columns ?? [] : csvColumns.value)
const canPreflightImport = computed(() => workbookImport.value ? !!workbookSource.value && !!mappingColumns.value.length
  : !!csvContent.value.trim() && (importFormat.value === 'STANDARD' || !!csvColumns.value.length))
const canCommitImport = computed(() => validatedImport.value === importGeneration && !!importReport.value?.rows.length
  && (importFormat.value === 'STANDARD' || !!importReport.value.preview_token)
  && !importReport.value.errors.length && importReport.value.rows.every(row => !row.errors.length))
const eligibleSessions = computed(() => {
  const known = confirmedSessions.value.filter(item =>
    mode.value !== 'participants' || data.value?.members.some(member => member.room_id === item.room_id))
  const scoped = sessionChoices.value?.session
  return scoped && !known.some(item => item.id === scoped.id) ? [...known, scoped] : known
})
const members = computed(() => data.value?.members.filter(item => item.room_id === selectedSession.value?.room_id) ?? [])
const shifts = computed(() => data.value?.shifts.filter(item => item.room_id === draft.roomId) ?? [])
const sessionParticipants = computed(() => editParticipants.value.filter(item =>
  item.session_id === draft.sessionId && item.is_current,
))
const intervalCaptures = computed(() => editCaptures.value.filter(item =>
  !!selectedSession.value && captureMatchesSession(item, selectedSession.value)
    && item.is_current && ['INTERVAL', 'CUMULATIVE'].includes(item.reading_kind_code)
    && !!item.coverage_end_at && item.coverage_end_at >= (selectedSession.value.actual_start_at ?? '')
    && item.coverage_end_at <= (selectedSession.value.actual_end_at ?? '')
    && (item.reading_kind_code === 'CUMULATIVE' || !!item.coverage_start_at
      && item.coverage_start_at >= (selectedSession.value.actual_start_at ?? '')),
))
const correctedMetric = computed(() => editMetrics.value.find(item => item.id === draft.metricSupersedesId))
const sessionCaptures = computed(() => intervalCaptures.value.filter(item => !correctedMetric.value
  || (item.coverage_end_at === correctedMetric.value.interval_end_at
    && (item.reading_kind_code === 'CUMULATIVE' || item.coverage_start_at === correctedMetric.value.interval_start_at))))
const baselineCaptures = computed(() => {
  const final = endCapture.value
  if (!final?.series_key || !final.coverage_start_at || !final.coverage_end_at) return []
  return intervalCaptures.value.filter(item => item.id !== final.id && item.reading_kind_code === 'CUMULATIVE'
    && item.scope_code === final.scope_code && item.session_id === final.session_id
    && item.room_id === final.room_id && item.business_date === final.business_date
    && item.source_system_code === final.source_system_code && item.series_key === final.series_key
    && item.coverage_start_at === final.coverage_start_at && !!item.coverage_end_at
    && item.coverage_end_at < final.coverage_end_at!
    && item.coverage_end_at >= (selectedSession.value?.actual_start_at ?? '')
    && (!correctedMetric.value || item.coverage_end_at === correctedMetric.value.interval_start_at))
})
const confirmedMetrics = computed(() => editMetrics.value.filter(item => item.is_current))
const correctableMetrics = computed(() => editMetrics.value.filter(item =>
  item.session_id === draft.sessionId && item.is_latest && item.status_code !== 'VOID'))
const attributableParticipants = computed(() => {
  if (attributionRevision.value) return editParticipants.value.filter(item => item.id === attributionRevision.value?.participant_id)
  return data.value?.participants.filter(item => item.is_current
    && data.value?.metrics.some(metric => metric.is_current && metric.session_id === item.session_id)) ?? []
})
const eligibleMetrics = computed(() => confirmedMetrics.value.filter(item => item.session_id === selectedParticipant.value?.session_id
  && (!attributionRevision.value || item.metric_key === attributionRevision.value.metric_key)))
const gsvSources = computed(() => editCaptures.value.filter(item =>
  item.participant_id === draft.participantId && item.scope_code === 'PARTICIPANT'
    && item.reading_kind_code === 'INTERVAL' && item.is_current && item.gsv !== null
    && (!selectedMetric.value?.interval_start_at || !item.coverage_start_at
      || inputTime(item.coverage_start_at) === inputTime(selectedMetric.value.interval_start_at))
    && (!selectedMetric.value?.interval_end_at || !item.coverage_end_at
      || inputTime(item.coverage_end_at) === inputTime(selectedMetric.value.interval_end_at)),
))
const prerequisites = computed<Record<Mode, string>>(() => ({
  sessions: data.value?.rooms.length ? '' : '请先在项目中关联直播间。',
  participants: eligibleParticipantsReason(),
  captures: data.value?.rooms.length ? '' : '请先在项目中关联直播间。',
  metrics: confirmedSessions.value.length ? '' : '请先确认一场实播。',
  attributions: attributableParticipants.value.length ? '' : '请先确认同一场实播的实际参与和经营区间。',
}))
const currentSection = computed(() => sections.find(item => item.key === mode.value))
const editorTitle = computed(() => captureRevision.value ? '更正经营读数' : attributionRevision.value ? '更正个人归因'
  : draft.metricSupersedesId ? '更正经营区间' : currentSection.value?.action)
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body

function captureMatchesSession(capture: Capture, session: Session) {
  return (capture.scope_code === 'SESSION' && capture.session_id === session.id)
    || (capture.scope_code === 'ROOM_DAY' && capture.room_id === session.room_id && capture.business_date === session.business_date)
}

function reviewRowKey(record: ReviewRow) {
  return record.kind + ':' + record.affected_id + ':' + record.reason
}

function invalidateImport() {
  importGeneration += 1
  importReport.value = undefined
  importError.value = ''
  validatedImport.value = undefined
}

watch([csvContent, projectId], () => {
  csvColumns.value = []
  workbookSource.value = undefined
  columnMapping.value = {}
  invalidateImport()
}, { flush: 'sync' })
watch(columnMapping, invalidateImport, { flush: 'sync' })
watch(importFormat, (next, previous) => {
  if (next === 'XLSX' || previous === 'XLSX') setWorkbookSource(undefined)
  else invalidateImport()
}, { flush: 'sync' })
watch(importScope, () => {
  importTemplate.value = undefined
  csvContent.value = ''
  csvColumns.value = []
  setWorkbookSource(undefined)
  invalidateImport()
  if (importOpen.value) void loadImportTemplate()
}, { flush: 'sync' })
watch(importOpen, open => {
  if (!open && workbookImport.value) setWorkbookSource(undefined)
}, { flush: 'sync' })

async function loadImportTemplate() {
  if (templateLoading.value || importTemplate.value) return
  templateLoading.value = true
  const scope = importScope.value
  try {
    const query = scope === 'ROOM_DAY' ? '?scope_code=ROOM_DAY' : ''
    const template = await request<ImportTemplate>(captureImportPath + 'template/' + query)
    if (importScope.value === scope) importTemplate.value = template
  } catch (failure) {
    if (!workbookImport.value) importError.value = errorMessage(failure)
  } finally {
    templateLoading.value = false
    if (importOpen.value && importScope.value !== scope && !importTemplate.value) void loadImportTemplate()
  }
}

function openImport() {
  csvContent.value = ''
  csvColumns.value = []
  workbookSource.value = undefined
  columnMapping.value = {}
  importFormat.value = 'STANDARD'
  importScope.value = confirmedSessions.value.length ? 'SESSION' : 'ROOM_DAY'
  invalidateImport()
  copied.value = ''
  importSessionId.value = confirmedSessions.value[0]?.id
  importRoomId.value = data.value?.rooms[0]?.id
  importOpen.value = true
  void loadImportTemplate()
}

async function downloadImportTemplate() {
  importError.value = ''
  await loadImportTemplate()
  if (!importTemplate.value) return
  const blob = new Blob(['\uFEFF', importTemplate.value.csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = importScope.value === 'ROOM_DAY' ? 'MBOSS-直播间业务日读数模板.csv' : 'MBOSS-经营读数模板.csv'
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function copyImportId(id: number) {
  try {
    await navigator.clipboard.writeText(String(id))
    copied.value = '已复制编号 ' + id
  } catch {
    copied.value = '请选中页面显示的编号并复制。'
  }
}

async function readImportFile(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || importAction.value) return
  invalidateImport()
  const maximum = importTemplate.value?.max_bytes
  if (!maximum) {
    importError.value = '请先读取 CSV 模板。'
    return
  }
  if (file.size > maximum) {
    importError.value = `CSV 文件须在 ${maximum / 1024} KiB 以内。`
    return
  }
  // 即使新文件内容与原文件相同，也重新确认本次选择的表头。
  csvColumns.value = []
  columnMapping.value = {}
  const token = importGeneration
  importAction.value = 'file'
  try {
    const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer())
    if (token === importGeneration) csvContent.value = content
  } catch {
    if (token === importGeneration) importError.value = '文件无法读取，请选择 UTF-8 编码的 CSV。'
  } finally {
    importAction.value = undefined
  }
}

function mappingValue(mapping: CsvMapping, key: string) {
  const source = mapping[key]
  return source && 'value' in source ? source.value : ''
}

function setWorkbookSource(source: WorkbookMappingSource | undefined) {
  if (source && (!workbookImport.value || !importOpen.value)) return
  workbookSource.value = source
  // 列号只对应当前工作表和表头行，每次重新读取都要求重选列。
  columnMapping.value = {}
}

function updateColumnMapping(mapping: CsvMapping) {
  const sessionId = mappingValue(mapping, 'session_id')
  const participant = mapping.live_participant_id
  if (participant && 'value' in participant && sessionId !== mappedSessionId.value) {
    // 固定参与段只能与当时选中的固定场次一起使用。
    delete mapping.live_participant_id
  }
  columnMapping.value = mapping
}

function csvWithinLimit(content: string) {
  const maximum = importTemplate.value?.max_bytes
  if (!maximum || new TextEncoder().encode(content).length <= maximum) return true
  importError.value = `CSV 文件须在 ${maximum / 1024} KiB 以内。`
  return false
}

async function loadImportColumns() {
  if (importAction.value || importFormat.value !== 'MAPPED' || !csvContent.value.trim()) return
  invalidateImport()
  const content = csvContent.value
  if (!csvWithinLimit(content)) return
  const token = importGeneration
  importAction.value = 'columns'
  try {
    const result = await request<ImportColumns>(captureImportPath + 'columns/', 'POST', { csv: content })
    if (token !== importGeneration) return
    csvColumns.value = result.columns.filter(column => column.label.trim())
    if (!csvColumns.value.length) importError.value = result.errors?.join(' ') || '表头没有可映射的 CSV 列。'
  } catch (failure) {
    if (token === importGeneration) importError.value = errorMessage(failure)
  } finally { importAction.value = undefined }
}

function importMappingPayload() {
  const fields = captureMappingFields.value
  const columns = new Set(mappingColumns.value.map(item => item.index))
  const mapping: CsvMapping = {}
  for (const field of fields) {
    const source = columnMapping.value[field.key]
    if (!source) {
      if (field.required) throw new Error(`请选择${field.label}来源。`)
      continue
    }
    if ('column' in source) {
      if (!columns.has(source.column)) throw new Error(`请重新选择${field.label}来源。`)
      mapping[field.key] = source
    } else {
      const value = source.value.trim()
      if (!field.allowFixed || !value) throw new Error(`请填写${field.label}的固定值，或清空可选来源。`)
      mapping[field.key] = { value }
    }
  }
  const session = mappingValue(mapping, 'session_id')
  if (session && !fixedSessionOptions.value.some(item => item.value === session)) throw new Error('请选择当前品牌已确认的实播场次。')
  const participant = mappingValue(mapping, 'live_participant_id')
  if (participant && !fixedParticipantOptions.value.some(item => item.value === participant)) throw new Error('请选择当前场次已确认的实际参与段。')
  const room = mappingValue(mapping, 'project_room_id')
  if (room && !fixedRoomOptions.value.some(item => item.value === room)) throw new Error('请选择当前品牌的直播间关联。')
  const kind = mappingValue(mapping, 'reading_kind_code')
  if (['CUMULATIVE', 'INTERVAL'].includes(kind) && (!mapping.coverage_start_at || !mapping.coverage_end_at)) {
    throw new Error('累计读数或区间读数须选择覆盖开始和覆盖结束的来源。')
  }
  if (kind === 'CUMULATIVE' && !mapping.series_key) throw new Error('累计读数须选择累计序列编号来源。')
  return mapping
}

async function runImport(action: 'preflight' | 'commit') {
  if (!projectId.value || importAction.value || !canPreflightImport.value || (action === 'commit' && !canCommitImport.value)) return
  const project = projectId.value
  const content = csvContent.value
  const useWorkbook = workbookImport.value
  importError.value = ''
  if (!useWorkbook && !csvWithinLimit(content)) return
  const mapped = importFormat.value !== 'STANDARD'
  const previewToken = action === 'commit' && mapped ? importReport.value?.preview_token : undefined
  if (action === 'preflight') invalidateImport()
  const token = importGeneration
  importAction.value = action
  try {
    const data = useWorkbook ? { workbook: workbookSource.value?.workbook } : { csv: content }
    const path = captureImportPath + (useWorkbook ? 'workbook/' : '') + action + '/'
    const report = await request<ImportReport>(path, 'POST', {
      project_id: project, ...data, scope_code: importScope.value === 'ROOM_DAY' ? 'ROOM_DAY' : undefined,
      column_mapping: mapped ? importMappingPayload() : undefined, preview_token: previewToken,
    })
    if (token !== importGeneration) return
    importReport.value = report
    validatedImport.value = action === 'preflight' ? token : undefined
    if (report.committed) {
      const existing = report.rows.length - report.new_count
      notice.value = `导入完成 · 新增 ${report.new_count} 条` + (existing ? `，已登记 ${existing} 条` : '')
      importOpen.value = false
      await reload()
    }
  } catch (failure) {
    if (token !== importGeneration) return
    if (mapped && action === 'commit' && failure instanceof ApiError && [400, 409].includes(failure.status)) {
      invalidateImport()
      importError.value = useWorkbook ? '预检凭据已失效或来源已变化，请重新预检工作簿。' : '预检凭据已失效或来源已变化，请重新预检 CSV。'
    } else importError.value = failure instanceof Error && !(failure instanceof ApiError) ? failure.message : errorMessage(failure)
  } finally {
    importAction.value = undefined
  }
}

function eligibleParticipantsReason() {
  if (!confirmedSessions.value.length) return '请先确认一场实播。'
  if (!confirmedSessions.value.some(item => data.value?.members.some(member => member.room_id === item.room_id))) {
    return '请先在计划排班中添加对应直播间的人员角色。'
  }
  return ''
}

function byName(items: Named[] = []) {
  return items.map(item => ({ label: item.name, value: item.id }))
}

function byLabel(items: { id: number; label: string }[] = []) {
  return items.map(item => ({ label: item.label, value: item.id }))
}

function recordColumns(key: Mode) {
  if (key === 'captures' || key === 'metrics') return [...columns, ...amountColumns, actionColumn]
  if (key === 'attributions') return [...columns, amountColumns[1]!, actionColumn]
  return [...columns, { ...actionColumn, width: 170 }]
}

function inputTime(value?: string | null) {
  const parts = value?.match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2})(?:\.(\d+))?)?/)
  if (!parts) return ''
  const milliseconds = parts[3]?.slice(0, 3).replace(/0+$/, '')
  if ((!parts[2] || parts[2] === '00') && !milliseconds) return parts[1]!
  return parts[1] + ':' + (parts[2] ?? '00') + (milliseconds ? '.' + milliseconds : '')
}

async function reload(id = projectId.value) {
  if (!id) return
  const generation = ++loadRequest
  loading.value = true
  loadError.value = ''
  try {
    const result = await request<OperatingData>('/api/preview/operating/?' + new URLSearchParams({ project_id: String(id) }))
    if (generation === loadRequest) data.value = result
  } catch (failure) {
    if (generation === loadRequest) loadError.value = errorMessage(failure)
  } finally {
    if (generation === loadRequest) loading.value = false
  }
}

async function initialize() {
  loading.value = true
  loadError.value = ''
  try {
    const [catalog, projectList] = await Promise.all([
      request<{ today: string }>('/api/preview/options/'),
      request<{ items: Named[] }>('/api/preview/projects/'),
    ])
    today.value = catalog.today
    projects.value = projectList.items
    projectId.value = projectList.items[0]?.id
    if (projectId.value) await reload()
  } catch (failure) {
    loadError.value = errorMessage(failure)
  } finally {
    loading.value = false
  }
}

function selectProject(id: number) {
  projectId.value = id
  data.value = undefined
  referenceScope.value = undefined
  revisionScope.value = undefined
  notice.value = ''
  void reload(id)
}

function openReferenceReview(kind: 'sessions' | 'participants', record: Session | Participant) {
  if (!projectId.value) return
  const participant = kind === 'participants' ? record as Participant : undefined
  referenceScope.value = {
    projectId: projectId.value,
    sessionId: participant?.session_id ?? record.id,
    participantId: participant?.id,
    label: record.label,
  }
}

function openLiveRevision(kind: 'sessions' | 'participants', record: Session | Participant) {
  if (!projectId.value) return
  const target = { projectId: projectId.value, id: record.id, label: record.label, version: record.revision_no }
  if (kind === 'sessions') {
    const session = record as Session
    revisionScope.value = { ...target, kind, day: session.business_date ?? '',
      start: inputTime(session.actual_start_at), end: inputTime(session.actual_end_at) }
  } else {
    const participant = record as Participant
    const session = data.value?.sessions.find(item => item.id === participant.session_id)
    revisionScope.value = { ...target, kind, start: inputTime(participant.joined_at), end: inputTime(participant.left_at),
      memberId: participant.member_id ?? undefined, share: participant.performance_share ?? '',
      members: data.value?.members.filter(member => member.room_id === session?.room_id).map(member => ({
        value: member.id, label: `${member.name} · ${member.role_name}`,
      })) ?? [],
    }
  }
}

function finishLiveRevision() {
  revisionScope.value = undefined
  notice.value = '实播更正草稿已保存，请核对后确认。'
  void reload()
}

async function discardLiveRevision(key: 'sessions' | 'participants', line: LiveLine) {
  if (!projectId.value || saving.value) return
  saving.value = true
  loadError.value = ''
  try {
    await request(`/api/preview/${collections[key]}/${line.id}/discard-revision/`, 'POST', { project_id: projectId.value })
    notice.value = '更正草稿已撤销。'
    await reload()
  } catch (failure) {
    loadError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

function selectRoom(id: number) {
  draft.roomId = id
  draft.shiftId = undefined
}

function resetSessionChoices() {
  choiceRequest += 1
  sessionChoices.value = undefined
  choicesLoading.value = false
}

async function loadSessionChoices(sessionId: number) {
  if (!projectId.value) return
  resetSessionChoices()
  const generation = choiceRequest
  choicesLoading.value = true
  try {
    const query = new URLSearchParams({ project_id: String(projectId.value), session_id: String(sessionId) })
    const result = await request<SessionChoices>('/api/preview/operating/session-choices/?' + query)
    if (generation === choiceRequest) sessionChoices.value = result
  } catch (failure) {
    if (generation === choiceRequest) formError.value = errorMessage(failure)
  } finally {
    if (generation === choiceRequest) choicesLoading.value = false
  }
}

function selectSession(id: number) {
  resetSessionChoices()
  draft.sessionId = id
  draft.memberId = undefined
  draft.participantId = undefined
  draft.endCaptureId = undefined
  draft.baselineCaptureId = undefined
  draft.metricSupersedesId = undefined
  draft.intervalRoi = ''
  draft.roiSource = ''
  draft.correctionReason = ''
  draft.share = ''
  draft.start = inputTime(selectedSession.value?.actual_start_at)
  draft.end = inputTime(selectedSession.value?.actual_end_at)
  draft.readingAt = draft.end
  if (mode.value === 'metrics' || mode.value === 'captures') void loadSessionChoices(id)
}

function selectEndCapture(id: number) {
  draft.endCaptureId = id
  draft.baselineCaptureId = undefined
  if (endCapture.value?.reading_kind_code === 'INTERVAL') {
    draft.start = inputTime(endCapture.value.coverage_start_at) || draft.start
  }
  draft.end = inputTime(endCapture.value?.coverage_end_at) || draft.end
}

function selectBaselineCapture(id: number) {
  draft.baselineCaptureId = id
  draft.start = inputTime(baselineCapture.value?.coverage_end_at) || draft.start
}

function selectMetricRevision(id?: number) {
  setMetricRevision(correctableMetrics.value.find(item => item.id === id))
}

function setMetricRevision(original?: Interval) {
  draft.metricSupersedesId = original?.id
  draft.correctionReason = ''
  // 区间采用的来源和 ROI 须重新确认；更正沿用原覆盖区间。
  draft.intervalRoi = ''
  draft.roiSource = ''
  draft.endCaptureId = undefined
  draft.baselineCaptureId = undefined
  draft.start = inputTime(original?.interval_start_at ?? selectedSession.value?.actual_start_at)
  draft.end = inputTime(original?.interval_end_at ?? selectedSession.value?.actual_end_at)
}

function selectParticipant(id: number) {
  const participant = editParticipants.value.find(item => item.id === id)
  draft.participantId = id
  draft.metricId = undefined
  draft.gsvSourceId = undefined
  if (eligibleMetrics.value.length === 1) draft.metricId = eligibleMetrics.value[0]?.id
  if (draft.attributionMethod === 'HOST_SHARE' && selectedParticipant.value?.role_code
    && selectedParticipant.value.role_code !== 'HOST') selectMethod('MANUAL')
  if (participant && sessionChoices.value?.session.id !== participant.session_id) void loadSessionChoices(participant.session_id)
}

function selectMethod(value: string) {
  draft.attributionMethod = value
  if (value === 'HOST_SHARE') draft.gmv = ''
  draft.confirm = value !== 'UNRESOLVED'
}

function open(key: Mode) {
  if (!data.value || loading.value || prerequisites.value[key]) return
  resetEditor(key)
  if (key === 'sessions') sessionKey = crypto.randomUUID()
  if (data.value.rooms.length === 1) draft.roomId = data.value.rooms[0]?.id
  if (key === 'captures' && !confirmedSessions.value.length) selectCaptureScope('ROOM_DAY')
  const choices = key === 'metrics' ? eligibleSessions.value.filter(item => data.value?.captures.some(capture =>
    captureMatchesSession(capture, item) && capture.is_current && ['INTERVAL', 'CUMULATIVE'].includes(capture.reading_kind_code),
  )) : eligibleSessions.value
  const candidates = choices.length ? choices : eligibleSessions.value
  if (key !== 'sessions' && key !== 'attributions' && candidates.length === 1) selectSession(candidates[0]!.id)
  if (key === 'attributions' && attributableParticipants.value.length === 1) {
    selectParticipant(attributableParticipants.value[0]!.id)
  }
}

function resetEditor(key: Mode) {
  resetSessionChoices()
  Object.assign(draft, emptyDraft())
  captureRevision.value = undefined
  attributionRevision.value = undefined
  mode.value = key
  formError.value = ''
  notice.value = ''
}

function selectCaptureScope(scope: string) {
  draft.captureScope = scope
  if (scope === 'ROOM_DAY') draft.businessDate = ''
  draft.participantId = undefined
  draft.start = ''
  draft.end = ''
  draft.readingAt = ''
  if (scope === 'SESSION' && confirmedSessions.value.length === 1) selectSession(confirmedSessions.value[0]!.id)
  else {
    draft.sessionId = undefined
    resetSessionChoices()
  }
}

function selectReadingKind(value: string) {
  draft.readingKind = value
  if (value === 'UNRESOLVED') draft.confirm = false
}

function openCaptureRevision(record: Capture) {
  if (!record.can_correct) return
  resetEditor('captures')
  captureRevision.value = record
  draft.versionKey = ''
  draft.recordKey = record.source_record_key
  draft.readingKind = record.reading_kind_code
  draft.seriesKey = record.series_key ?? ''
  draft.readingAt = inputTime(record.captured_at)
  draft.start = inputTime(record.coverage_start_at)
  draft.end = inputTime(record.coverage_end_at)
  draft.gmv = record.gmv ?? ''
  draft.gsv = record.gsv ?? ''
  draft.adSpend = record.ad_spend ?? ''
  draft.confirm = false
}

function openReview(review: ReviewRow) {
  if (!review.record) return
  if (review.kind === 'captures') {
    openCaptureRevision(review.record)
  } else if (review.kind === 'metrics') {
    resetEditor('metrics')
    draft.sessionId = review.record.session_id
    setMetricRevision(review.record)
    void loadSessionChoices(review.record.session_id)
  } else {
    resetEditor('attributions')
    attributionRevision.value = review.record
    draft.participantId = review.record.participant_id
    draft.attributionMethod = review.record.method
    // 人工金额和个人 GSV 需对新上游版本重新核对后录入。
    void loadSessionChoices(review.record.session_id)
  }
}

function close() {
  if (!saving.value) {
    resetSessionChoices()
    mode.value = undefined
  }
}

function required<T>(value: T | undefined, message: string): T {
  if (value === undefined || value === '') throw new Error(message)
  return value
}

function amount(value: string, label: string, signed = false) {
  const text = value.trim()
  if (!text) return undefined
  const valid = signed ? /^-?\d+(?:\.\d+)?$/ : /^\d+(?:\.\d+)?$/
  if (!valid.test(text)) throw new Error(label + '须填写十进制数。')
  return text
}

function period(allowPoint = false) {
  const start = required(inputTime(draft.start), '请填写开始时间。')
  const end = required(inputTime(draft.end), '请填写结束时间。')
  if (end < start || (!allowPoint && end === start)) throw new Error('请检查开始及结束时刻的顺序。')
  return { start, end }
}

function exactLocalTime(value?: string | null) {
  return value?.replace(/(?:[+-][0-9]{2}:[0-9]{2}|Z)$/, '')
}

function retainSourceTime(value: string | undefined, original?: string | null) {
  return original && value === inputTime(original) ? exactLocalTime(original) : value
}

function payload(key: Mode): [path: string, body: Record<string, unknown>] {
  const confirm = draft.confirm
  if (key === 'sessions') {
    const { start, end } = period()
    return ['/api/preview/live-sessions/', {
      project_room_id: required(draft.roomId, '请选择直播间。'), planned_shift_id: draft.shiftId,
      session_key: sessionKey, business_date: required(draft.businessDate, '请选择实播业务日。'),
      actual_start_at: start, actual_end_at: end, confirm,
    }]
  }
  if (key === 'participants') {
    const { start, end } = period()
    return ['/api/preview/live-participants/', {
      session_id: required(draft.sessionId, '请选择实播场次。'),
      member_id: required(draft.memberId, '请选择员工及房间角色。'),
      joined_at: start, left_at: end,
      performance_share: selectedMember.value?.role_code === 'HOST' ? amount(draft.share, '主播实际份额') : undefined,
      confirm,
    }]
  }
  if (key === 'captures') {
    const timedReading = ['CUMULATIVE', 'INTERVAL'].includes(draft.readingKind)
    const { start, end } = timedReading || draft.start || draft.end
      ? period(draft.readingKind !== 'INTERVAL') : { start: undefined, end: undefined }
    const readingAt = required(inputTime(draft.readingAt), '请填写读取时刻。')
    if (end && readingAt < end) throw new Error('读取时刻不能早于覆盖结束。')
    const gmv = amount(draft.gmv, 'GMV')
    const gsv = amount(draft.gsv, 'GSV', true)
    const adSpend = amount(draft.adSpend, '投放消耗')
    if (confirm && gmv === undefined && gsv === undefined && adSpend === undefined) throw new Error('确认前请填写至少一项来源数值。')
    const original = captureRevision.value
    const scope = original ? {
      supersedes_id: original.id, correction_reason: required(draft.correctionReason.trim(), '请填写更正原因。'),
    } : {
      source_record_key: required(draft.recordKey.trim(), '请填写来源记录编号。'),
      ...(draft.captureScope === 'ROOM_DAY' ? {
        scope_code: 'ROOM_DAY', project_room_id: required(draft.roomId, '请选择直播间。'),
        business_date: required(draft.businessDate, '请选择业务日。'),
      } : { session_id: required(draft.sessionId, '请选择实播场次。'), live_participant_id: draft.participantId }),
    }
    return ['/api/preview/metric-captures/', {
      project_id: projectId.value, ...scope, source_version_key: required(draft.versionKey.trim(), '请填写来源版本。'),
      captured_at: retainSourceTime(readingAt, original?.captured_at),
      coverage_start_at: retainSourceTime(start, original?.coverage_start_at),
      coverage_end_at: retainSourceTime(end, original?.coverage_end_at), reading_kind_code: draft.readingKind,
      series_key: draft.readingKind === 'CUMULATIVE' ? required(draft.seriesKey.trim(), '请填写累计序列编号。') : undefined,
      gmv, gsv, ad_spend: adSpend, confirm,
    }]
  }
  if (key === 'metrics') {
    const { start, end } = period()
    const captureId = required(draft.endCaptureId, '请选择结束读数。')
    if (confirm && endCapture.value?.reading_kind_code === 'CUMULATIVE' && !draft.baselineCaptureId) {
      throw new Error('确认累计差量前，请选择同序列的基线读数。')
    }
    const reportedRoi = amount(draft.intervalRoi, '区间 ROI', true)
    const roiSource = draft.roiSource.trim() || undefined
    if ((reportedRoi === undefined) !== (roiSource === undefined)) throw new Error('区间 ROI 和同区间来源说明须一并提供。')
    const final = endCapture.value
    const recordedStart = correctedMetric.value?.interval_start_at
      ?? baselineCapture.value?.coverage_end_at ?? (final?.reading_kind_code === 'INTERVAL' ? final.coverage_start_at : undefined)
    const recordedEnd = correctedMetric.value?.interval_end_at ?? final?.coverage_end_at
    return ['/api/preview/session-metrics/', {
      session_id: required(draft.sessionId, '请选择实播场次。'),
      interval_start_at: retainSourceTime(start, recordedStart), interval_end_at: retainSourceTime(end, recordedEnd),
      end_capture_id: captureId, baseline_capture_id: draft.baselineCaptureId, confirm,
      reported_roi: reportedRoi, roi_source_reference: roiSource, supersedes_id: draft.metricSupersedesId,
      correction_reason: draft.metricSupersedesId ? required(draft.correctionReason.trim(), '请填写经营区间更正原因。') : undefined,
    }]
  }
  const gmv = draft.attributionMethod === 'HOST_SHARE' ? undefined : amount(draft.gmv, '个人 GMV')
  const adSpend = amount(draft.adSpend, '个人投放消耗')
  const note = draft.note.trim() || undefined
  if ((gmv !== undefined || adSpend !== undefined) && !note) throw new Error('人工归因数值须填写归因依据。')
  return ['/api/preview/performance-attributions/', {
    live_participant_id: required(draft.participantId, '请选择实际参与记录。'),
    session_metric_id: required(draft.metricId, '请选择经营区间。'),
    attribution_method_code: draft.attributionMethod, attributed_gmv: gmv, attributed_ad_spend: adSpend,
    gsv_source_capture_id: draft.gsvSourceId, attribution_note: note, confirm,
    supersedes_id: attributionRevision.value?.id,
    correction_reason: attributionRevision.value ? required(draft.correctionReason.trim(), '请填写更正原因。') : undefined,
  }]
}

async function save() {
  if (!mode.value || saving.value || choicesLoading.value) return
  saving.value = true
  formError.value = ''
  try {
    const [path, body] = payload(mode.value)
    const result = await request<{ id: number; status_code: string }>(path, 'POST', body)
    notice.value = '记录已保存 · ' + (statuses[result.status_code] ?? result.status_code)
    mode.value = undefined
    await reload()
  } catch (failure) {
    formError.value = failure instanceof Error && failure.constructor === Error ? failure.message : errorMessage(failure)
  } finally {
    saving.value = false
  }
}

function openConfirmation(key: Mode, line: Line) {
  formError.value = ''
  notice.value = ''
  confirming.value = { key, line }
}

async function confirmRecord() {
  if (!confirming.value || !projectId.value || saving.value) return
  const { key, line } = confirming.value
  saving.value = true
  formError.value = ''
  try {
    const path = '/api/preview/' + collections[key] + '/' + line.id + '/confirm/'
    await request(path, 'POST', { project_id: projectId.value })
    confirming.value = undefined
    notice.value = '记录已确认。'
    await reload()
  } catch (failure) {
    formError.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

onMounted(initialize)
</script>

<template>
  <div class="page-heading"><h1>实播与经营</h1></div>
  <a-alert v-if="loadError" class="business-alert" type="error" show-icon role="alert" :message="loadError">
    <template #action><a-button size="small" @click="projectId ? reload() : initialize()">重试</a-button></template>
  </a-alert>
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-empty v-if="!loading && !projects.length && !loadError" description="暂无品牌项目" />
  <template v-else>
    <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="reload()">
      <a-form-item label="项目" html-for="operating-project">
        <a-select id="operating-project" :value="projectId" aria-label="项目" :options="byName(projects)"
          show-search option-filter-prop="label" placeholder="选择品牌项目" @update:value="selectProject" />
      </a-form-item>
      <a-button html-type="submit" :disabled="!projectId" :loading="loading">刷新记录</a-button>
    </a-form>
    <section class="business-panel business-table" aria-label="实播与经营记录">
      <a-tabs v-model:active-key="activeTab">
        <a-tab-pane v-for="section in sections" :key="section.key" :tab="section.label">
          <div class="business-actions operating-toolbar">
            <a-button type="primary" :disabled="loading || !data || !!prerequisites[section.key]"
              @click="open(section.key)">{{ section.action }}</a-button>
            <a-button v-if="section.key === 'captures'" :disabled="loading || !data || (!confirmedSessions.length && !data.rooms.length)"
              @click="openImport">批量导入读数</a-button>
            <span v-if="data && prerequisites[section.key]" class="muted">{{ prerequisites[section.key] }}</span>
          </div>
          <a-table row-key="id" size="middle" :loading="loading" :columns="recordColumns(section.key)"
            :data-source="data?.[section.key] ?? []" :pagination="false"
            :scroll="{ x: section.key === 'sessions' || section.key === 'participants' ? 550 : 750 }"
            :locale="{ emptyText: loading ? '正在读取记录…' : section.empty }">
            <template #bodyCell="{ column, text, record }">
              <a-tag v-if="column.key === 'status'" :color="text === 'CONFIRMED' ? 'success' : text === 'INCOMPLETE' ? 'warning' : 'default'">
                {{ (section.key === 'sessions' || section.key === 'participants') && text === 'CONFIRMED' && !record.is_current
                  ? '历史确认' : statuses[text] ?? text }}
              </a-tag>
              <template v-else-if="column.key === 'record' && (section.key === 'sessions' || section.key === 'participants')">
                {{ record.label }} <span v-if="record.revision_no > 1" class="muted">· V{{ record.revision_no }}</span>
                <div v-if="record.correction_reason" class="muted">{{ record.correction_reason }}</div>
              </template>
              <span v-else-if="column.key === 'gmv' || column.key === 'gsv'" class="operating-money">{{ formatDecimal(text) }}</span>
              <div v-else-if="column.key === 'actions'" class="business-actions">
                <a-button v-if="record.can_confirm" type="link" size="small"
                  :disabled="saving || loading" @click="openConfirmation(section.key, record)">确认记录</a-button>
                <a-button v-if="section.key === 'captures' && record.can_correct" type="link" size="small"
                  :disabled="saving || loading" @click="openCaptureRevision(record)">更正读数</a-button>
                <a-button v-if="(section.key === 'sessions' || section.key === 'participants') && record.status_code === 'CONFIRMED'"
                  type="link" size="small" :disabled="loading" @click="openReferenceReview(section.key, record)">核对引用</a-button>
                <a-button v-if="(section.key === 'sessions' || section.key === 'participants') && record.can_revise"
                  type="link" size="small" :disabled="loading" @click="openLiveRevision(section.key, record)">登记更正</a-button>
                <a-popconfirm v-if="(section.key === 'sessions' || section.key === 'participants') && record.can_discard_revision"
                  title="撤销这份未确认的更正草稿？" ok-text="撤销" cancel-text="返回" @confirm="discardLiveRevision(section.key, record)">
                  <a-button type="link" size="small" :disabled="saving || loading">撤销草稿</a-button>
                </a-popconfirm>
              </div>
            </template>
          </a-table>
        </a-tab-pane>
        <a-tab-pane key="reviews" tab="待复核">
          <a-table :row-key="reviewRowKey" size="middle"
            :loading="loading" :columns="reviewColumns" :data-source="data?.reviews ?? []" :pagination="{ pageSize: 12 }"
            :scroll="{ x: 690 }" :locale="{ emptyText: '当前项目暂无待复核记录。' }">
            <template #bodyCell="{ column, record }">
              <span v-if="column.key === 'reason'">{{ reviewReasons[record.reason] ?? '请核对来源' }}</span>
              <div v-else-if="column.key === 'actions' && record.record" class="business-actions">
                <a-button v-if="record.record.can_confirm" type="link" size="small"
                  @click="openConfirmation(record.kind, record.record)">确认记录</a-button>
                <a-button v-if="record.record.status_code !== 'VOID'" type="link" size="small"
                  @click="openReview(record)">{{ reviewActions[record.kind as keyof typeof reviewActions] }}</a-button>
              </div>
            </template>
          </a-table>
        </a-tab-pane>
        <a-tab-pane key="funnel" tab="漏斗与高阶指标">
          <FunnelSourcesPanel v-if="projectId && data" :key="projectId" :project-id="projectId" :today="today"
            source-path="/api/preview/operating/funnel-sources/" definition-path="/api/preview/operating/funnel-definitions/"
            :rooms="data.rooms" :sessions="confirmedSessions" />
        </a-tab-pane>
      </a-tabs>
    </section>
  </template>

  <LiveReferenceReview :scope="referenceScope" @close="referenceScope = undefined" />
  <LiveFactRevision :scope="revisionScope" @close="revisionScope = undefined" @saved="finishLiveRevision" />

  <a-modal wrap-class-name="business-dialog" :open="!!mode" :title="editorTitle" :ok-text="draft.confirm ? '保存并确认' : '保存'"
    :confirm-loading="saving" :ok-button-props="{ disabled: choicesLoading }" :mask-closable="false"
    :keyboard="!saving" :width="710" @ok="save" @cancel="close">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <a-form v-if="mode" layout="vertical" :disabled="saving" :colon="false" @finish="save">
      <p v-if="captureRevision" class="muted">{{ captureRevision.label }} · {{ captureRevision.source_system_code }} · {{ captureRevision.source_line_key }}</p>
      <p v-if="attributionRevision" class="muted">{{ attributionRevision.label }} · 请选择本区间当前的已确认版本。</p>
      <div class="business-grid">
        <template v-if="mode === 'sessions'">
          <a-form-item label="直播间" html-for="operating-room" required>
            <a-select id="operating-room" :value="draft.roomId" aria-label="直播间" :options="byName(data?.rooms)"
              placeholder="选择直播间" :get-popup-container="popupContainer" @update:value="selectRoom" />
          </a-form-item>
          <a-form-item label="关联计划班次" html-for="operating-shift">
            <a-select id="operating-shift" v-model:value="draft.shiftId" aria-label="关联计划班次" :options="byLabel(shifts)"
              :disabled="!draft.roomId" allow-clear placeholder="选择关联班次" :get-popup-container="popupContainer" />
          </a-form-item>
          <a-form-item label="实播业务日" html-for="operating-day" required>
            <a-input id="operating-day" v-model:value="draft.businessDate" type="date" />
          </a-form-item>
        </template>
        <a-form-item v-if="mode === 'captures' && !captureRevision" label="读数范围" html-for="operating-capture-scope" required>
          <a-select id="operating-capture-scope" :value="draft.captureScope" aria-label="读数范围" :options="captureScopes"
            :get-popup-container="popupContainer" @update:value="selectCaptureScope" />
        </a-form-item>
        <template v-if="mode === 'captures' && !captureRevision && draft.captureScope === 'ROOM_DAY'">
          <a-form-item label="直播间" html-for="operating-capture-room" required>
            <a-select id="operating-capture-room" v-model:value="draft.roomId" aria-label="直播间" :options="byName(data?.rooms)"
              placeholder="选择品牌项目关联的直播间" :get-popup-container="popupContainer" />
          </a-form-item>
          <a-form-item label="业务日" html-for="operating-capture-day" required>
            <a-input id="operating-capture-day" v-model:value="draft.businessDate" type="date" />
          </a-form-item>
        </template>
        <a-form-item v-if="mode === 'participants' || mode === 'metrics' || (mode === 'captures' && !captureRevision && draft.captureScope === 'SESSION')"
          label="实播场次" html-for="operating-session" required>
          <a-select id="operating-session" :value="draft.sessionId" aria-label="实播场次" :options="byLabel(eligibleSessions)"
            :disabled="!!draft.metricSupersedesId"
            show-search option-filter-prop="label" placeholder="选择已确认实播" :get-popup-container="popupContainer" @update:value="selectSession" />
        </a-form-item>
        <template v-if="mode === 'participants'">
          <a-form-item label="员工及房间角色" html-for="operating-member" required>
            <a-select id="operating-member" v-model:value="draft.memberId" aria-label="员工及房间角色" show-search option-filter-prop="label"
              :disabled="!draft.sessionId" :get-popup-container="popupContainer" placeholder="选择已确认的房间人员角色"
              :options="members.map(member => ({ value: member.id, label: member.name + ' · ' + member.role_name }))" />
          </a-form-item>
          <a-form-item v-if="selectedMember?.role_code === 'HOST'" label="主播实际份额" html-for="operating-share" extra="例如 0.5 表示 50%。">
            <a-input id="operating-share" v-model:value="draft.share" inputmode="decimal" :maxlength="48" />
          </a-form-item>
        </template>
        <template v-if="mode === 'captures'">
          <a-form-item v-if="!captureRevision && draft.captureScope === 'SESSION'" label="实际参与（可选）"
            html-for="operating-capture-participant" extra="留空时登记场次级读数。">
            <a-select id="operating-capture-participant" v-model:value="draft.participantId" aria-label="实际参与（可选）"
              :options="byLabel(sessionParticipants)" :disabled="!draft.sessionId" allow-clear
              placeholder="选择实际参与段" :get-popup-container="popupContainer" />
          </a-form-item>
          <a-form-item label="来源记录编号" html-for="operating-record" required>
            <a-input id="operating-record" v-model:value="draft.recordKey" :disabled="!!captureRevision" :maxlength="128" />
          </a-form-item>
          <a-form-item label="来源版本" html-for="operating-version" required>
            <a-input id="operating-version" v-model:value="draft.versionKey" :maxlength="64" />
          </a-form-item>
          <a-form-item label="读数类型" html-for="operating-reading" required>
            <a-select id="operating-reading" :value="draft.readingKind" aria-label="读数类型" :options="readingKinds"
              :get-popup-container="popupContainer" @update:value="selectReadingKind" />
          </a-form-item>
          <a-form-item v-if="draft.readingKind === 'CUMULATIVE'" label="累计序列编号" html-for="operating-series" required>
            <a-input id="operating-series" v-model:value="draft.seriesKey" :maxlength="128" />
          </a-form-item>
          <a-form-item label="读取时刻" html-for="operating-reading-at" required>
            <a-input id="operating-reading-at" v-model:value="draft.readingAt" type="datetime-local" step="0.001" />
          </a-form-item>
          <a-form-item v-if="captureRevision" label="更正原因" html-for="operating-capture-reason" required>
            <a-input id="operating-capture-reason" v-model:value="draft.correctionReason" :maxlength="4000" />
          </a-form-item>
        </template>
        <template v-if="mode === 'metrics'">
          <a-form-item v-if="correctableMetrics.length" label="更正已有区间" html-for="operating-metric-revision">
            <a-select id="operating-metric-revision" :value="draft.metricSupersedesId" aria-label="更正已有区间" allow-clear
              :options="byLabel(correctableMetrics)" :get-popup-container="popupContainer" @update:value="selectMetricRevision" />
          </a-form-item>
          <a-form-item v-if="draft.metricSupersedesId" label="更正原因" html-for="operating-metric-reason" required>
            <a-input id="operating-metric-reason" v-model:value="draft.correctionReason" :maxlength="4000" />
          </a-form-item>
          <a-form-item label="结束读数" html-for="operating-final-capture" required>
            <a-select id="operating-final-capture" :value="draft.endCaptureId" aria-label="结束读数" :options="byLabel(sessionCaptures)"
              :disabled="!draft.sessionId || choicesLoading" placeholder="选择已确认读数" :get-popup-container="popupContainer" @update:value="selectEndCapture" />
          </a-form-item>
          <a-form-item v-if="endCapture?.reading_kind_code === 'CUMULATIVE'" label="基线读数" html-for="operating-base-capture"
            :required="draft.confirm" extra="累计差量使用同一序列的区间起止读数。">
            <a-select id="operating-base-capture" :value="draft.baselineCaptureId" aria-label="基线读数" :options="byLabel(baselineCaptures)"
              :not-found-content="'暂无同范围、同序列的可用基线'" placeholder="选择已确认基线"
              :get-popup-container="popupContainer" @update:value="selectBaselineCapture" />
          </a-form-item>
          <a-form-item label="已确认区间 ROI" html-for="operating-interval-roi" extra="录入同区间的已核对倍数，可留空。">
            <a-input id="operating-interval-roi" v-model:value="draft.intervalRoi" inputmode="decimal" />
          </a-form-item>
          <a-form-item label="ROI 来源说明" html-for="operating-roi-source" :required="!!draft.intervalRoi.trim()">
            <a-input id="operating-roi-source" v-model:value="draft.roiSource" :maxlength="255" />
          </a-form-item>
        </template>
        <template v-if="timeFields[mode]">
          <a-form-item :label="timeFields[mode]?.start" html-for="operating-start"
            :required="mode !== 'captures' || ['INTERVAL', 'CUMULATIVE'].includes(draft.readingKind)">
            <a-input id="operating-start" v-model:value="draft.start" :disabled="mode === 'metrics' && !!draft.metricSupersedesId"
              type="datetime-local" step="0.001" />
          </a-form-item>
          <a-form-item :label="timeFields[mode]?.end" html-for="operating-end"
            :required="mode !== 'captures' || ['INTERVAL', 'CUMULATIVE'].includes(draft.readingKind)">
            <a-input id="operating-end" v-model:value="draft.end" :disabled="mode === 'metrics' && !!draft.metricSupersedesId"
              type="datetime-local" step="0.001" />
          </a-form-item>
        </template>
        <template v-if="mode === 'attributions'">
          <a-form-item label="实际参与" html-for="operating-attribution-participant" required>
            <a-select id="operating-attribution-participant" :value="draft.participantId" aria-label="实际参与"
              :options="byLabel(attributableParticipants)" show-search option-filter-prop="label" placeholder="选择已确认的实际参与段"
              :disabled="!!attributionRevision" :get-popup-container="popupContainer" @update:value="selectParticipant" />
          </a-form-item>
          <a-form-item label="经营区间" html-for="operating-metric" required
            :extra="attributionRevision && !eligibleMetrics.length && !choicesLoading ? '请先复核并确认该经营区间。' : undefined">
            <a-select id="operating-metric" v-model:value="draft.metricId" aria-label="经营区间" :options="byLabel(eligibleMetrics)"
              :disabled="!draft.participantId || choicesLoading" placeholder="选择该场次的已确认区间"
              :get-popup-container="popupContainer" @change="draft.gsvSourceId = undefined" />
          </a-form-item>
          <a-form-item label="归因方法" html-for="operating-method" required>
            <a-select id="operating-method" :value="draft.attributionMethod" aria-label="归因方法"
              :options="attributionMethods.filter(item => item.value !== 'HOST_SHARE' || !selectedParticipant?.role_code || selectedParticipant.role_code === 'HOST')"
              :get-popup-container="popupContainer" @update:value="selectMethod" />
          </a-form-item>
          <a-form-item label="个人 GSV 来源" html-for="operating-gsv-source" extra="从同一实际参与段的已确认区间读数选取。">
            <a-select id="operating-gsv-source" v-model:value="draft.gsvSourceId" aria-label="个人 GSV 来源" :options="byLabel(gsvSources)"
              :disabled="!draft.participantId || !draft.metricId" allow-clear placeholder="选择个人区间读数" :get-popup-container="popupContainer" />
          </a-form-item>
        </template>
        <template v-if="mode === 'captures' || mode === 'attributions'">
          <a-form-item v-if="mode === 'captures' || draft.attributionMethod !== 'HOST_SHARE'"
            :label="mode === 'captures' ? 'GMV' : '个人 GMV'" html-for="operating-gmv">
            <a-input id="operating-gmv" v-model:value="draft.gmv" inputmode="decimal" :maxlength="48" suffix="元" />
          </a-form-item>
          <a-form-item v-if="mode === 'captures'" label="GSV" html-for="operating-gsv">
            <a-input id="operating-gsv" v-model:value="draft.gsv" inputmode="decimal" :maxlength="48" suffix="元" />
          </a-form-item>
          <a-form-item :label="mode === 'captures' ? '投放消耗' : '个人投放消耗'" html-for="operating-spend">
            <a-input id="operating-spend" v-model:value="draft.adSpend" inputmode="decimal" :maxlength="48" suffix="元" />
          </a-form-item>
        </template>
      </div>
      <a-form-item v-if="mode === 'attributions'" label="归因依据" html-for="operating-note"
        extra="填写人工归因金额或消耗时需提供可复核依据。">
        <a-textarea id="operating-note" v-model:value="draft.note" :rows="2" :maxlength="4000" />
      </a-form-item>
      <a-form-item v-if="attributionRevision" label="更正原因" html-for="operating-attribution-reason" required>
        <a-input id="operating-attribution-reason" v-model:value="draft.correctionReason" :maxlength="4000" />
      </a-form-item>
      <a-checkbox v-model:checked="draft.confirm" :disabled="(mode === 'attributions' && draft.attributionMethod === 'UNRESOLVED')
        || (mode === 'captures' && draft.readingKind === 'UNRESOLVED')">
        保存后确认
      </a-checkbox>
      <p v-if="mode !== 'attributions'" class="muted operating-time-note">时刻统一使用北京时间。</p>
    </a-form>
  </a-modal>
  <a-modal wrap-class-name="business-dialog" :open="!!confirming" title="确认已保存记录" ok-text="确认记录" :confirm-loading="saving"
    :mask-closable="false" :keyboard="!saving" @ok="confirmRecord" @cancel="!saving && (confirming = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <p v-if="confirming">{{ confirming.line.label }}</p>
    <template v-if="confirming && 'correction_reason' in confirming.line && confirming.line.correction_reason">
      <p>{{ confirming.line.correction_reason }}</p>
      <p class="muted">确认后，新登记和核算将使用当前版本。已经冻结的来源保留原记录。</p>
    </template>
  </a-modal>
  <a-modal wrap-class-name="business-dialog" :open="importOpen" title="批量导入经营读数" :width="760"
    :mask-closable="false" :keyboard="!importAction" :closable="!importAction" @cancel="!importAction && (importOpen = false)">
    <a-alert v-if="importError" class="business-alert" type="error" show-icon role="alert" :message="importError" />
    <p>品牌项目 {{ projects.find(item => item.id === projectId)?.name }}</p>
    <div class="business-actions operating-toolbar">
      <a-radio-group v-model:value="importScope" aria-label="导入读数范围" :disabled="!!importAction">
        <a-radio value="SESSION" :disabled="!confirmedSessions.length">场次或参与段</a-radio>
        <a-radio value="ROOM_DAY" :disabled="!data?.rooms.length">直播间业务日</a-radio>
      </a-radio-group>
    </div>
    <div class="business-actions operating-toolbar">
      <a-radio-group v-model:value="importFormat" aria-label="导入格式" :disabled="!!importAction">
        <a-radio value="STANDARD">MBOSS 标准模板</a-radio>
        <a-radio value="MAPPED">原始 CSV 列映射</a-radio>
        <a-radio value="XLSX">Excel 工作簿（XLSX）</a-radio>
      </a-radio-group>
      <a-button v-if="importFormat === 'STANDARD'" :loading="templateLoading" :disabled="!!importAction" @click="downloadImportTemplate">下载 CSV 模板</a-button>
      <span v-if="importTemplate" class="muted"><template v-if="!workbookImport">UTF-8 · </template>最多 {{ importTemplate.max_rows }} 条</span>
    </div>
    <details v-if="importFormat === 'STANDARD'" class="operating-toolbar">
      <summary>字段填写说明</summary>
      <ul>
        <li v-if="importScope === 'ROOM_DAY'">填写 <code>project_room_id</code> 直播间关联编号及 <code>business_date</code> 业务日。</li>
        <li v-else>填写 <code>session_id</code> 场次编号。<code>live_participant_id</code> 参与编号可留空。</li>
        <li><code>source_record_key</code> 和 <code>source_version_key</code> 填可复核的来源记录编号及版本。同一记录含多行时，以 <code>source_line_key</code> 区分。</li>
        <li><code>captured_at</code> 填读取时刻。区间 <code>INTERVAL</code> 或累计 <code>CUMULATIVE</code> 须填覆盖起止，累计还须填写 <code>series_key</code>。时点填 <code>SNAPSHOT</code>，口径待核对填 <code>UNRESOLVED</code>。</li>
        <li><code>gmv</code>、<code>gsv</code>、<code>ad_spend</code> 填元，最多六位小数。缺失留空，零值填 0。</li>
      </ul>
    </details>
    <details v-if="importFormat === 'STANDARD' && importScope === 'SESSION'" class="operating-toolbar">
      <summary>查看场次及参与编号</summary>
      <a-form-item label="查找场次" html-for="capture-import-session">
        <a-select id="capture-import-session" v-model:value="importSessionId" aria-label="查找场次"
          :options="byLabel(confirmedSessions)" show-search option-filter-prop="label" :get-popup-container="popupContainer" />
      </a-form-item>
      <div v-if="importSession" class="business-actions operating-toolbar">
        <span>场次编号 <code data-testid="capture-import-session-id">{{ importSession.id }}</code></span>
        <a-button size="small" @click="copyImportId(importSession.id)">复制场次编号</a-button>
        <span class="muted">{{ formatDateTime(importSession.actual_start_at) }} 至 {{ formatDateTime(importSession.actual_end_at) }}</span>
      </div>
      <ul v-if="importParticipants.length" class="business-list" aria-label="已确认实际参与段">
        <li v-for="person in importParticipants" :key="person.id" class="business-actions">
          <span>{{ person.label }} · 参与编号 <code>{{ person.id }}</code></span>
          <a-button size="small" :aria-label="'复制参与编号 ' + person.label" @click="copyImportId(person.id)">复制</a-button>
        </li>
      </ul>
      <p v-else class="muted">此场次暂无已确认的参与段。</p>
      <p v-if="copied" class="muted" role="status">{{ copied }}</p>
    </details>
    <details v-if="importFormat === 'STANDARD' && importScope === 'ROOM_DAY'" class="operating-toolbar">
      <summary>查看直播间关联编号</summary>
      <a-form-item label="查找直播间" html-for="capture-import-room">
        <a-select id="capture-import-room" v-model:value="importRoomId" aria-label="查找直播间"
          :options="byName(data?.rooms)" show-search option-filter-prop="label" :get-popup-container="popupContainer" />
      </a-form-item>
      <div v-if="importRoomId" class="business-actions operating-toolbar">
        <span>直播间关联编号 <code data-testid="capture-import-room-id">{{ importRoomId }}</code></span>
        <a-button size="small" @click="copyImportId(importRoomId)">复制关联编号</a-button>
        <span v-if="copied" class="muted" role="status">{{ copied }}</span>
      </div>
    </details>
    <a-form layout="vertical" :disabled="!!importAction">
      <template v-if="!workbookImport">
        <a-form-item label="选择本地 CSV" html-for="capture-import-file">
          <input id="capture-import-file" type="file" accept=".csv,text/csv" :disabled="!!importAction || templateLoading" @change="readImportFile" />
        </a-form-item>
        <a-form-item label="CSV 内容" html-for="capture-import-content"
          :extra="importFormat === 'STANDARD' ? '可粘贴完整 CSV。时刻用北京时间，例如 2026-11-12T22:00:00。' : '保留第一行表头及原始列顺序。时刻用北京时间，日期和时间之间可用 T 或一个空格。'">
          <a-textarea id="capture-import-content" v-model:value="csvContent" :rows="6" spellcheck="false" />
        </a-form-item>
      </template>
      <section v-if="importFormat !== 'STANDARD'" class="capture-column-mapping" aria-label="经营读数列映射">
        <div v-if="importFormat === 'MAPPED'" class="business-actions operating-toolbar">
          <a-button :loading="importAction === 'columns'" :disabled="!!importAction || !csvContent.trim()" @click="loadImportColumns">读取 CSV 表头</a-button>
          <span v-if="csvColumns.length" class="muted" role="status">已读取 {{ csvColumns.length }} 个可映射列</span>
        </div>
        <WorkbookImportSource v-else-if="importOpen" :key="projectId + '-' + importScope" id-prefix="capture-xlsx" :disabled="!!importAction" @change="setWorkbookSource" />
        <template v-if="mappingColumns.length">
          <p class="muted">选择每个字段的原始列。整批共用的归属、读数类型、时刻或编号可选固定值。金额留空表示缺失，零值填 0。</p>
          <p v-if="workbookImport" class="muted">读取与覆盖时刻使用北京时间，填写完整的 Excel 日期时间，或用 T 或单空格分隔日期和时间的文本。</p>
          <CsvColumnMapping id-prefix="capture-map" :columns="mappingColumns" :fields="captureMappingFields" :mapping="columnMapping"
            :disabled="!!importAction" @update:mapping="updateColumnMapping">
            <template #fixed="{ field, value, inputId, setValue }">
              <a-select v-if="['session_id', 'live_participant_id', 'project_room_id', 'reading_kind_code'].includes(field.key)"
                :id="inputId" :aria-label="field.label" :value="value || undefined"
                :options="field.key === 'session_id' ? fixedSessionOptions : field.key === 'live_participant_id' ? fixedParticipantOptions
                  : field.key === 'project_room_id' ? fixedRoomOptions : readingKinds"
                :get-popup-container="popupContainer" show-search option-filter-prop="label" placeholder="请选择"
                @update:value="(next: string) => setValue(next)" />
              <a-input v-else-if="fixedTimes.has(field.key)" :id="inputId" :value="value" type="datetime-local" step="1"
                @update:value="(next: string) => setValue(next)" />
              <a-input v-else-if="field.key === 'business_date'" :id="inputId" :value="value" type="date"
                @update:value="(next: string) => setValue(next)" />
              <a-input v-else :id="inputId" :value="value" :maxlength="fixedTextLimits[field.key]"
                @update:value="(next: string) => setValue(next)" />
            </template>
          </CsvColumnMapping>
        </template>
      </section>
    </a-form>
    <template v-if="importReport">
      <a-alert v-for="message in importReport.errors" :key="message" class="business-alert" type="error" show-icon role="alert" :message="message" />
      <a-alert v-if="canCommitImport" class="business-alert" type="success" show-icon role="status"
        :message="`预检通过，共 ${importReport.rows.length} 条 · 提交后再确认读数`" />
      <ul v-if="importReport.rows.length" class="business-list" :aria-label="workbookImport ? '工作簿逐行结果' : 'CSV 逐行结果'">
        <li v-for="row in importReport.rows" :key="row.line">
          <div class="business-actions">
            <strong>第 {{ row.line }} 行</strong>
            <span class="import-record">{{ row.source_record_key }}</span>
            <a-tag v-if="row.outcome === 'ERROR'" color="error">需修正</a-tag>
            <a-tag v-else-if="row.outcome === 'EXISTING'">已登记 · {{ statuses[row.status_code ?? ''] }}</a-tag>
            <a-tag v-else :color="row.status_code === 'INCOMPLETE' ? 'warning' : 'success'">可导入 · {{ statuses[row.status_code ?? ''] }}</a-tag>
            <span v-if="row.session_id" class="muted">
              场次 {{ row.session_id }}<template v-if="row.live_participant_id"> · 参与 {{ row.live_participant_id }}</template>
            </span>
            <span v-if="row.project_room_id && row.business_date" class="muted">
              {{ data?.rooms.find(room => room.id === row.project_room_id)?.name ?? '直播间关联 #' + row.project_room_id }} · {{ row.business_date }}
            </span>
          </div>
          <div v-if="row.mapped_values" class="muted operating-money import-amounts" aria-label="映射金额（元）">
            <span>GMV {{ formatDecimal(row.mapped_values.gmv) }}</span>
            <span>GSV {{ formatDecimal(row.mapped_values.gsv) }}</span>
            <span>投放消耗 {{ formatDecimal(row.mapped_values.ad_spend) }}</span>
            <span>（元）</span>
          </div>
          <div v-for="(issue, index) in row.errors" :key="index" class="import-issue">
            <code v-if="issue.field">{{ issue.field }}</code> {{ issue.message }}
          </div>
        </li>
      </ul>
    </template>
    <template #footer>
      <a-button :disabled="!!importAction" @click="importOpen = false">取消</a-button>
      <a-button :loading="importAction === 'preflight'" :disabled="!!importAction || !canPreflightImport"
        @click="runImport('preflight')">{{ workbookImport ? '预检工作簿' : '预检 CSV' }}</a-button>
      <a-button type="primary" :loading="importAction === 'commit'" :disabled="!!importAction || !canCommitImport"
        @click="runImport('commit')">提交导入</a-button>
    </template>
  </a-modal>
</template>

<style scoped>
.operating-toolbar { margin-bottom: 12px; }
.operating-money { font-variant-numeric: tabular-nums; }
.operating-time-note { margin: 6px 0 0; }
.import-record { overflow-wrap: anywhere; }
.import-issue { margin-top: 4px; }
.import-amounts { display: flex; flex-wrap: wrap; gap: 4px 12px; margin-top: 4px; }
.capture-column-mapping { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--line); }
</style>
