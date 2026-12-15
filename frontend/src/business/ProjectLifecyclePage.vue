<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 维护项目归属、关系和收费依据，填报项目月度目标并核对目标分解。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import ProjectHealthHistory from './ProjectHealthHistory.vue'
import TargetObjectWeights, { objectWeightLabels, weightCandidateOptions, weightIdentity, type ObjectWeightDraft, type ObjectWeightResult,
  type ObjectWeightScope, type ObjectWeightSuggestion, type WeightCandidate } from './TargetObjectWeights.vue'
import './records.css'

type Mode = 'profile' | 'rooms' | 'roster' | 'terms' | 'end' | 'targets'
type Value = string | number | number[] | null | undefined
interface Option { value: string | number; label: string }
interface Named { id: number; name: string }
interface Version { id: number; revision_no: number; name: string; department_name: string; status_code: string;
  effective_from_at: string; effective_to_at: string | null; change_reason: string | null; health_code: string | null }
interface Term { id: number; revision_no: number; valid_from: string; valid_to: string | null; status_code: string;
  terms_reference: string | null; commission_kind_label: string; commission_kind_code: string;
  commission_rate: string | null; commission_amount: string | null; commission_note: string | null;
  base_service_fee: string | null; settlement_rate: string | null; invoice_tax_rate: string | null; cooperation_mode_code: string }
interface Breakdown { target_scope_code: string; metric_code: string; business_date?: string | null;
  project_room_id?: number | null; room_name?: string | null;
  member_id?: number | null; member_name?: string | null; target_value?: string | null; weight?: string | null; basis_note?: string | null }
interface Target { id: number; revision_no: number; status_code: string; target_gsv: string | null;
  target_settlement: string | null; target_roi: string | null; change_reason: string | null; breakdowns: Breakdown[]
  decomposition_rule_version: string | null; day_weight_basis: DayWeightBasis | null; scope_weight_suggestions?: ObjectWeightResult[] }
interface DayWeight { business_date: string; weight: string }
interface DayWeightBasis { day_weights: DayWeight[]; tail_day: string }
interface WeightSuggestion {
  version: string; basis: DayWeightBasis; digest: string; total_weight: string; target_roi: string | null
  days: { business_date: string; weight: string; target_gsv: string | null; target_settlement: string | null
    gsv_tail: string | null; settlement_tail: string | null }[]
}
interface Context {
  today: string
  project: Named & { department_id: number; current_revision_no: number; status_code: string; starts_on: string; ends_on: string | null;
    health_code: string | null; grade_code: string | null; assessment_note: string | null }
  versions: Version[]; rooms: (Named & { room_id: number; valid_from: string; valid_to: string | null })[]
  roster: (Named & { employee_id: number; role_code: string; role_name: string })[]
  terms: Term[]; targets: Target[]
  valid_budget_days: { date_from: string; date_to: string } | null
  scope_weight_options?: { room_options: WeightCandidate[]; member_options: WeightCandidate[] }
  room_options: Named[]; department_options: Named[]; employee_options: Named[]; member_options: Named[]
  cooperation_modes: Option[]; commission_kinds: Option[]; breakdown_scopes: Option[]; breakdown_metrics: Option[]
}
interface Field { key: string; label: string; kind?: 'date' | 'datetime-local' | 'area' | 'decimal'; options?: Option[]; required?: boolean; multi?: boolean }
interface BudgetBaseline { id?: number; startsOn: string; endsOn: string | null }
interface ObjectWeightEditor {
  open: boolean; rows: ObjectWeightDraft[]; tailId?: number; result?: ObjectWeightSuggestion; adopted?: ObjectWeightSuggestion
  loading: boolean; error: string; sequence: number
}

const base = '/api/preview/project-lifecycle/'
const projectOptions = ref<Option[]>([])
const projectId = ref<number>()
const month = ref('')
const data = ref<Context>()
const loadedScope = ref('')
const busy = ref(true)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const notice = ref('')
const mode = ref<Mode>()
const draft = reactive<Record<string, Value>>({})
const breakdowns = ref<Breakdown[]>([])
const confirming = ref<number>()
const weightMode = ref(false)
const dayWeights = ref<(DayWeight & { key: number })[]>([])
const tailDay = ref<string>()
const suggestion = ref<WeightSuggestion>()
const adopted = ref<WeightSuggestion>()
const suggestionLoading = ref(false)
const suggestionError = ref('')
const objectScopes: ObjectWeightScope[] = ['ROOM', 'EMPLOYEE']
const newObjectEditor = (): ObjectWeightEditor => ({ open: false, rows: [], loading: false, error: '', sequence: 0 })
const objectWeights = reactive({ ROOM: newObjectEditor(), EMPLOYEE: newObjectEditor() })
const budgetBaseline = ref<BudgetBaseline>()
const budgetNeedsRefresh = ref(false)
const budgetRefreshing = ref(false)
const budgetRefreshNotice = ref('')
let requestSequence = 0
let writeKey = ''
let weightRowKey = 0
let suggestionSequence = 0

const status: Record<string, string> = { ONGOING: '存续', ENDED: '结束', CONFIRMED: '已确认', DRAFT: '待确认', INCOMPLETE: '待补齐', VOID: '已作废' }
const health = [{ value: 'GREEN', label: '绿灯' }, { value: 'YELLOW', label: '黄灯' }, { value: 'RED', label: '红灯' }]
const scope = computed(() => projectId.value && month.value ? `${projectId.value}/${month.value}` : '')
const current = computed(() => scope.value === loadedScope.value ? data.value : undefined)
const ongoing = computed(() => current.value?.project.status_code === 'ONGOING')
const activeRooms = computed(() => current.value?.rooms.filter(row => row.valid_from <= current.value!.today
  && (!row.valid_to || row.valid_to > current.value!.today)) ?? [])
const latestBudget = computed(() => current.value?.targets[0])
// 已有版本时保存会生成更正草稿，入口和弹窗都说明本次操作。
const titles = computed<Record<Mode, string>>(() => ({
  profile: '变更项目资料', rooms: '调整直播间', roster: '调整项目人员', terms: '登记收费条款', end: '结束项目',
  targets: latestBudget.value ? '更正月度目标' : '填报月度目标',
}))
const tailDays = computed(() => [...new Set(dayWeights.value.map(row => row.business_date).filter(Boolean))]
  .sort().map(day => ({ value: day, label: day })))
const suggestionColumns = [
  { key: 'day', dataIndex: 'business_date', title: '业务日', width: 124 },
  { key: 'weight', dataIndex: 'weight', title: '权重', width: 108, align: 'right' as const },
  { key: 'gsv', dataIndex: 'target_gsv', title: 'GSV（元）', width: 160, align: 'right' as const },
  { key: 'settlement', dataIndex: 'target_settlement', title: '结款（元）', width: 160, align: 'right' as const },
]
const objectChoices = computed(() => ({ ROOM: current.value?.scope_weight_options?.room_options ?? [],
  EMPLOYEE: current.value?.scope_weight_options?.member_options ?? [] }))
const objectLimit = 100
const manualRoomOptions = computed(() => weightCandidateOptions(objectChoices.value.ROOM))
const hasWeightEditors = computed(() => weightMode.value || objectScopes.some(key => objectWeights[key].open))
const needsWeightAdoption = computed(() => (weightMode.value && !adopted.value)
  || objectScopes.some(key => objectWeights[key].open && !objectWeights[key].adopted))
const weightPreviews = computed(() => ({ DAY: adopted.value?.days, ROOM: objectWeights.ROOM.adopted?.items,
  EMPLOYEE: objectWeights.EMPLOYEE.adopted?.items }))
const isWeightScope = (value: string): value is keyof typeof weightPreviews.value => Object.hasOwn(weightPreviews.value, value)
function replacedMetrics(scopeCode: string) {
  const row = isWeightScope(scopeCode) ? weightPreviews.value[scopeCode]?.[0] : undefined
  return row ? [...(row.target_gsv != null ? ['GSV'] : []), ...(row.target_settlement != null ? ['SETTLEMENT'] : [])] : []
}
const visibleManualBreakdowns = computed(() => breakdowns.value.map((line, index) => ({ line, index }))
  .filter(({ line }) => !replacedMetrics(line.target_scope_code).includes(line.metric_code)))
const breakdownCount = computed(() => visibleManualBreakdowns.value.length + Object.entries(weightPreviews.value)
  .reduce((total, [key, rows]) => total + (rows?.length ?? 0) * replacedMetrics(key).length, 0))
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const named = (items: Named[] = []): Option[] => items.map(item => ({ value: item.id, label: item.name }))
const reason: Field = { key: 'change_reason', label: '变更依据', kind: 'area', required: true }
const day: Field = { key: 'effective_on', label: '生效日期', kind: 'date', required: true }
const amount = (key: string, label: string): Field => ({ key, label, kind: 'decimal' })

const fields = computed<Field[]>(() => {
  const context = current.value
  if (!context) return []
  switch (mode.value) {
    case 'profile': return [{ key: 'name', label: '项目名称', required: true },
      { key: 'department_id', label: '所属部门', options: named(context.department_options), required: true },
      { key: 'health_code', label: '项目健康度', options: health }, { key: 'grade_code', label: '项目等级' },
      { key: 'effective_at', label: '生效时刻（北京时间）', kind: 'datetime-local', required: true },
      { key: 'assessment_note', label: '考核标准', kind: 'area' }, reason]
    case 'rooms': return [day, { key: 'room_ids', label: '项目直播间', options: named(context.room_options), required: true, multi: true }, reason]
    case 'roster': return [day, { key: 'leader_id', label: '项目负责人', options: named(context.employee_options), required: true },
      { key: 'host_ids', label: '项目主播名单', options: named(context.employee_options), multi: true, required: true }, reason]
    case 'terms': return [day,
      { key: 'cooperation_mode_code', label: '合作模式', options: context.cooperation_modes, required: true },
      { key: 'commission_kind_code', label: '佣金类型', options: context.commission_kinds, required: true },
      amount('base_service_fee', '基础服务费（元）'), amount('settlement_rate', '结款率'),
      ...(draft.commission_kind_code === 'RATE' ? [amount('commission_rate', '佣金率')]
        : draft.commission_kind_code === 'AMOUNT' ? [amount('commission_amount', '佣金金额（元）')]
          : draft.commission_kind_code === 'TEXT' ? [{ key: 'commission_note', label: '佣金原文' }] : []),
      amount('invoice_tax_rate', '开票税率'), { key: 'terms_reference', label: '收费条款依据', kind: 'area', required: true }]
    case 'end': return [{ key: 'ends_on', label: '最后业务日', kind: 'date', required: true }, reason]
    case 'targets': return [amount('target_gsv', '月度 GSV 目标（元）'), amount('target_settlement', '月度结款目标（元）'),
      amount('target_roi', '月度 ROI 目标（倍）'), ...(budgetBaseline.value?.id ? [reason] : [])]
    default: return []
  }
})

function readContext(id: number, period: string) {
  const search = new URLSearchParams({ project_id: String(id), period_month: `${period}-01` })
  return request<Context>(`${base}?${search}`)
}

async function reload() {
  const token = ++requestSequence
  if (!projectId.value || !scope.value) { busy.value = false; return }
  const key = scope.value
  busy.value = true
  error.value = ''
  try {
    const context = await readContext(projectId.value, month.value)
    if (token === requestSequence) { data.value = context; loadedScope.value = key }
  } catch (failure) { if (token === requestSequence) error.value = errorMessage(failure) }
  finally { if (token === requestSequence) busy.value = false }
}

function baselineFrom(context: Context): BudgetBaseline {
  return { id: context.targets[0]?.id, startsOn: context.project.starts_on, endsOn: context.project.ends_on }
}

function matchesBudgetBaseline(context: Context) {
  const expected = budgetBaseline.value
  const actual = baselineFrom(context)
  return !!expected && actual.id === expected.id && actual.startsOn === expected.startsOn && actual.endsOn === expected.endsOn
}

function requireBudgetRefresh() {
  budgetNeedsRefresh.value = true
  budgetRefreshNotice.value = ''
  clearAllSuggestions()
  formError.value = '目标版本或项目有效期已变化。请重新读取最新目标，已填写的内容会保留。'
}

async function refreshBudget() {
  const context = current.value
  if (!context || mode.value !== 'targets' || saving.value || budgetRefreshing.value) return
  const requestedScope = scope.value
  budgetRefreshing.value = true
  formError.value = ''
  try {
    const latest = await readContext(context.project.id, month.value)
    if (mode.value !== 'targets' || scope.value !== requestedScope) return
    // 只更新来源基线，保留经办人填入的目标、权重、日期及变更依据。
    ++requestSequence
    data.value = latest
    loadedScope.value = requestedScope
    busy.value = false
    budgetBaseline.value = baselineFrom(latest)
    budgetNeedsRefresh.value = false
    writeKey = crypto.randomUUID()
    clearAllSuggestions()
    const revision = latest.targets[0]?.revision_no
    const result = revision ? `已读取目标版本 ${revision}` : '本月尚未填报月度目标'
    budgetRefreshNotice.value = `${result}。已保留当前录入。`
  } catch (failure) {
    if (mode.value === 'targets' && scope.value === requestedScope) formError.value = errorMessage(failure)
  } finally {
    budgetRefreshing.value = false
  }
}

function open(next: Mode) {
  const context = current.value
  if (!context) return
  for (const key of Object.keys(draft)) delete draft[key]
  const term = context.terms.find(row => row.status_code === 'CONFIRMED' && row.valid_from <= context.today
    && (!row.valid_to || row.valid_to > context.today))
  Object.assign(draft, { effective_on: context.today, ends_on: context.today,
    name: context.project.name, department_id: context.project.department_id, health_code: context.project.health_code,
    grade_code: context.project.grade_code, assessment_note: context.project.assessment_note,
    room_ids: activeRooms.value.map(row => row.room_id),
    leader_id: context.roster.find(row => row.role_code === 'PROJECT_LEAD')?.employee_id,
    host_ids: context.roster.filter(row => row.role_code === 'HOST').map(row => row.employee_id),
    cooperation_mode_code: term?.cooperation_mode_code ?? 'UNRESOLVED', commission_kind_code: term?.commission_kind_code ?? 'UNRESOLVED',
    commission_rate: term?.commission_rate, commission_amount: term?.commission_amount, commission_note: term?.commission_note,
    base_service_fee: term?.base_service_fee, settlement_rate: term?.settlement_rate, invoice_tax_rate: term?.invoice_tax_rate,
    target_gsv: latestBudget.value?.target_gsv, target_settlement: latestBudget.value?.target_settlement, target_roi: latestBudget.value?.target_roi,
  })
  breakdowns.value = latestBudget.value?.breakdowns.map(row => ({ ...row })) ?? []
  const previousWeights = next === 'targets' ? latestBudget.value?.day_weight_basis : undefined
  weightMode.value = !!previousWeights
  dayWeights.value = previousWeights?.day_weights.map(newWeightDay) ?? [newWeightDay()]
  tailDay.value = previousWeights?.tail_day
  for (const key of objectScopes) {
    const previous = next === 'targets' ? latestBudget.value?.scope_weight_suggestions?.find(item => item.basis.scope_code === key)?.basis : undefined
    const editor = objectWeights[key]
    editor.open = !!previous
    editor.rows = previous?.weights.map(row => newObjectWeight(row)) ?? [newObjectWeight()]
    editor.tailId = previous?.tail_id
  }
  clearAllSuggestions()
  budgetBaseline.value = next === 'targets' ? baselineFrom(context) : undefined
  budgetNeedsRefresh.value = false
  budgetRefreshNotice.value = ''
  writeKey = crypto.randomUUID()
  formError.value = ''
  mode.value = next
}

function newWeightDay(row?: DayWeight) {
  return { key: ++weightRowKey, business_date: row?.business_date ?? '', weight: row?.weight ?? '' }
}

function clearSuggestion() {
  suggestionSequence += 1
  suggestion.value = undefined
  adopted.value = undefined
  suggestionLoading.value = false
  suggestionError.value = ''
}

function newObjectWeight(row?: { object_id: number; weight: string }): ObjectWeightDraft {
  return { key: ++weightRowKey, object_id: row?.object_id, weight: row?.weight ?? '' }
}

function clearObjectSuggestion(key: ObjectWeightScope) {
  const editor = objectWeights[key]
  editor.sequence += 1
  editor.result = undefined
  editor.adopted = undefined
  editor.loading = false
  editor.error = ''
}

function clearAllSuggestions() {
  clearSuggestion()
  for (const key of objectScopes) clearObjectSuggestion(key)
}

function setObjectRows(key: ObjectWeightScope, rows: ObjectWeightDraft[]) {
  const editor = objectWeights[key]
  editor.rows = rows
  if (editor.tailId && !rows.some(row => row.object_id === editor.tailId)) editor.tailId = undefined
  clearObjectSuggestion(key)
}

function setObjectTail(key: ObjectWeightScope, id: number | undefined) {
  objectWeights[key].tailId = id
  clearObjectSuggestion(key)
}

function closeObjectWeights(key: ObjectWeightScope) {
  objectWeights[key].open = false
  clearObjectSuggestion(key)
}

function closeWeightMode() {
  weightMode.value = false
  clearSuggestion()
}

function updateDraft(key: string, value: Value) {
  draft[key] = value
  if (mode.value === 'targets' && ['target_gsv', 'target_settlement', 'target_roi'].includes(key)) clearAllSuggestions()
}

const positiveWeight = (value: string) => /^(?:\d{1,4}(?:\.\d{1,8})?|\.\d{1,8})$/.test(value) && /[1-9]/.test(value)
const targetAmounts = () => Object.fromEntries(['target_gsv', 'target_settlement', 'target_roi']
  .map(key => [key, String(draft[key] ?? '').trim()]).filter(([, value]) => !!value))

watch(dayWeights, () => {
  if (tailDay.value && !dayWeights.value.some(row => row.business_date === tailDay.value)) tailDay.value = undefined
  clearSuggestion()
}, { deep: true, flush: 'sync' })
watch(tailDay, clearSuggestion, { flush: 'sync' })

async function previewWeights() {
  const context = current.value
  if (!context || suggestionLoading.value || budgetNeedsRefresh.value || budgetRefreshing.value || saving.value) return
  clearSuggestion()
  const rows = dayWeights.value.map(row => ({ business_date: row.business_date, weight: row.weight.trim() }))
  const dates = rows.map(row => row.business_date)
  const bounds = context.valid_budget_days
  if (!bounds || rows.some(row => !row.business_date || row.business_date < bounds.date_from || row.business_date > bounds.date_to
      || !positiveWeight(row.weight))
      || new Set(dates).size !== dates.length || !tailDay.value || !dates.includes(tailDay.value)) {
    suggestionError.value = '请填写项目有效期间内互不重复的业务日和正权重，并从中选择尾差归属。'
    return
  }
  const amounts = targetAmounts()
  if (!amounts.target_gsv && !amounts.target_settlement) {
    suggestionError.value = '请先填写月度 GSV 或结款目标。'
    return
  }
  const token = suggestionSequence
  suggestionLoading.value = true
  try {
    const result = await request<WeightSuggestion>(`${base}targets/day-weight-suggestion/`, 'POST', {
      project_id: context.project.id, period_month: `${month.value}-01`, day_weights: rows, tail_day: tailDay.value, ...amounts,
    })
    if (token === suggestionSequence) suggestion.value = result
  } catch (failure) {
    if (token === suggestionSequence) suggestionError.value = errorMessage(failure)
  } finally { if (token === suggestionSequence) suggestionLoading.value = false }
}

async function previewObjectWeights(key: ObjectWeightScope) {
  const context = current.value
  const editor = objectWeights[key]
  if (!context || !editor.open || editor.loading || budgetNeedsRefresh.value || budgetRefreshing.value || saving.value) return
  clearObjectSuggestion(key)
  const rows = editor.rows.map(row => ({ object_id: row.object_id, weight: row.weight.trim() }))
  const choices = new Map(objectChoices.value[key].map(row => [row.object_id, row]))
  const identities = rows.flatMap(row => {
    const choice = row.object_id != null ? choices.get(row.object_id) : undefined
    return choice ? [weightIdentity(choice)] : []
  })
  if (rows.some(row => !positiveWeight(row.weight)) || new Set(identities).size !== rows.length
    || !editor.tailId || !rows.some(row => row.object_id === editor.tailId)) {
    editor.error = `请选择本月互不重复的${objectWeightLabels[key]}和正权重，并从中选择尾差归属。`
    return
  }
  const amounts = targetAmounts()
  if (!amounts.target_gsv && !amounts.target_settlement) {
    editor.error = '请先填写月度 GSV 或结款目标。'
    return
  }
  const token = editor.sequence
  const requestedScope = scope.value
  editor.loading = true
  try {
    const result = await request<ObjectWeightSuggestion>(`${base}targets/scope-weight-suggestion/`, 'POST', {
      project_id: context.project.id, period_month: `${month.value}-01`, scope_code: key, weights: rows, tail_id: editor.tailId, ...amounts,
    })
    if (token === editor.sequence && mode.value === 'targets' && scope.value === requestedScope) editor.result = result
  } catch (failure) {
    if (token === editor.sequence && scope.value === requestedScope) editor.error = errorMessage(failure)
  } finally { if (token === editor.sequence) editor.loading = false }
}

function targetLines() {
  if (visibleManualBreakdowns.value.some(({ line }) => line.target_scope_code === 'ROOM' && !line.project_room_id)) {
    throw new Error('请为直播间分解明细选择已确认的项目直播间。')
  }
  return visibleManualBreakdowns.value.map(({ line: row }) => ({
    target_scope_code: row.target_scope_code, metric_code: row.metric_code,
    project_room_id: row.target_scope_code === 'ROOM' ? row.project_room_id || undefined : undefined,
    business_date: ['DAY', 'EMPLOYEE_DAY'].includes(row.target_scope_code) ? row.business_date || undefined : undefined,
    member_id: ['EMPLOYEE', 'EMPLOYEE_DAY'].includes(row.target_scope_code) ? row.member_id || undefined : undefined,
    target_value: row.target_value?.trim() || undefined, weight: row.weight?.trim() || undefined, basis_note: row.basis_note?.trim() || undefined,
  }))
}

function addManualBreakdown() {
  const target_scope_code = ['DAY', 'EMPLOYEE', 'EMPLOYEE_DAY'].find(key => !replacedMetrics(key).includes('GSV')) ?? 'UNRESOLVED'
  breakdowns.value.push({ target_scope_code, metric_code: 'GSV' })
}

async function save() {
  const action = mode.value, context = current.value
  if (!action || !context || saving.value || budgetRefreshing.value || (action === 'targets' && budgetNeedsRefresh.value)) return
  const payload: Record<string, unknown> = { project_id: context.project.id }
  formError.value = ''
  saving.value = true
  try {
    for (const field of fields.value) {
      const raw = draft[field.key]
      const value = typeof raw === 'string' ? raw.trim() : raw
      const missing = value === '' || value == null || (Array.isArray(value) && !value.length)
      if (missing && field.required) throw new Error(`请填写${field.label}。`)
      if (!missing) payload[field.key] = value
      else if (action === 'profile' && ['health_code', 'grade_code', 'assessment_note'].includes(field.key)) payload[field.key] = null
    }
    if (action === 'profile' || action === 'end') payload.expected_revision_no = context.project.current_revision_no
    if (action === 'targets') {
      if (needsWeightAdoption.value) throw new Error('请先采用已打开维度的目标建议，或返回手工分解。')
      if (breakdownCount.value > 366) throw new Error('分解明细超过 366 条，请减少手工明细或权重对象。')
      const period = month.value
      const requestedScope = scope.value
      const latest = await readContext(context.project.id, period)
      if (mode.value !== action || scope.value !== requestedScope) return
      if (!matchesBudgetBaseline(latest)) { requireBudgetRefresh(); return }
      const scopeSuggestions = objectScopes.flatMap(key => {
        const choice = objectWeights[key].adopted
        return choice ? [{ basis: choice.basis, digest: choice.digest }] : []
      })
      Object.assign(payload, { period_month: `${period}-01`, request_key: writeKey,
        supersedes_id: budgetBaseline.value?.id, breakdowns: targetLines(),
        day_weight_suggestion: adopted.value ? { basis: adopted.value.basis, digest: adopted.value.digest } : undefined,
        scope_weight_suggestions: scopeSuggestions.length ? scopeSuggestions : undefined })
    }
    await request(`${base}${action}/`, 'POST', payload)
    mode.value = undefined
    notice.value = action === 'targets' ? '已保存月度目标草稿，请核对后确认。' : '项目维护记录已保存。'
    await reload()
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 409 && action === 'targets') {
      requireBudgetRefresh()
    } else formError.value = failure instanceof Error && !(failure instanceof ApiError) ? failure.message : errorMessage(failure)
  }
  finally { saving.value = false }
}

async function confirm(target: Target) {
  confirming.value = target.id
  try {
    await request(`${base}targets/${target.id}/confirm/`, 'POST', {})
    notice.value = `已确认目标版本 ${target.revision_no}。`
    await reload()
  } catch (failure) {
    error.value = failure instanceof ApiError && failure.status === 409
      ? '目标建议依据已变化，请更正月度目标并重新生成建议。' : errorMessage(failure)
  } finally { confirming.value = undefined }
}

watch(scope, () => { notice.value = ''; void reload() })
onMounted(async () => {
  try {
    const [list, config] = await Promise.all([
      request<{ items: (Named & { project_code: string })[] }>('/api/preview/projects/'),
      request<{ target_month: string }>('/api/preview/options/'),
    ])
    projectOptions.value = list.items.map(row => ({ value: row.id, label: `${row.name} · ${row.project_code}` }))
    projectId.value = list.items[0]?.id
    month.value = config.target_month.slice(0, 7)
    if (!projectId.value) busy.value = false
  } catch (failure) { error.value = errorMessage(failure); busy.value = false }
})
</script>

<template>
  <div class="page-heading"><h1>项目维护</h1></div>
  <a-alert v-if="error" type="error" :message="error" class="business-alert" show-icon />
  <a-alert v-if="notice" type="success" :message="notice" class="business-alert" show-icon />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="reload">
    <a-form-item label="品牌项目" html-for="lifecycle-project"><a-select id="lifecycle-project" v-model:value="projectId" :options="projectOptions" show-search option-filter-prop="label" /></a-form-item>
    <a-form-item label="目标月份" html-for="lifecycle-month"><a-input id="lifecycle-month" v-model:value="month" type="month" /></a-form-item>
    <a-button html-type="submit" :loading="busy" :disabled="!scope">刷新</a-button>
  </a-form>
  <section v-if="current" class="business-panel" aria-label="项目维护记录">
    <a-tabs>
      <a-tab-pane key="profile" tab="项目档案">
        <div class="business-actions"><a-button type="primary" :disabled="!ongoing" @click="open('profile')">变更项目资料</a-button>
          <a-button danger :disabled="!ongoing" @click="open('end')">结束项目</a-button></div>
        <ul class="business-list">
          <li v-for="row in current.versions" :key="row.id"><strong>{{ row.name }} · 第 {{ row.revision_no }} 版</strong>
            <div>{{ row.department_name }} · {{ status[row.status_code] }}<span v-if="row.health_code"> · {{ health.find(item => item.value === row.health_code)?.label }}</span></div>
            <span class="muted">{{ formatDateTime(row.effective_from_at) }} 起<span v-if="row.effective_to_at">，至 {{ formatDateTime(row.effective_to_at) }}</span><span v-if="row.change_reason"> · {{ row.change_reason }}</span></span>
          </li>
        </ul>
      </a-tab-pane>
      <a-tab-pane key="health-history" tab="健康度历史">
        <ProjectHealthHistory :project-id="current.project.id" :revision-no="current.project.current_revision_no" />
      </a-tab-pane>
      <a-tab-pane key="relations" tab="房间与人员">
        <div class="business-actions"><a-button type="primary" :disabled="!ongoing" @click="open('rooms')">调整直播间</a-button>
          <a-button :disabled="!ongoing" @click="open('roster')">调整项目人员</a-button></div>
        <div class="business-grid"><div><h3>直播间期间</h3><ul class="business-list"><li v-for="room in current.rooms" :key="room.id">
          <strong>{{ room.name }}</strong><div class="muted">{{ room.valid_from }} 起<span v-if="room.valid_to">，至 {{ room.valid_to }} 前</span></div></li></ul></div>
          <div><h3>当前项目名单</h3><ul class="business-list"><li v-for="person in current.roster" :key="person.id">{{ person.role_name }} · {{ person.name }}</li></ul></div></div>
      </a-tab-pane>
      <a-tab-pane key="terms" tab="收费条款">
        <a-button type="primary" :disabled="!ongoing" @click="open('terms')">登记收费条款</a-button>
        <ul class="business-list"><li v-for="row in current.terms" :key="row.id">
          <strong>第 {{ row.revision_no }} 版 · {{ status[row.status_code] }}</strong>
          <div>基础服务费 {{ row.base_service_fee ?? '未登记' }} · 结款率 {{ row.settlement_rate ?? '未登记' }} · 佣金{{ row.commission_kind_label }} {{ row.commission_rate ?? row.commission_amount ?? row.commission_note ?? '未登记' }}</div>
          <span class="muted">{{ row.valid_from }} 起<span v-if="row.valid_to">，至 {{ row.valid_to }} 前</span><span v-if="row.terms_reference"> · {{ row.terms_reference }}</span></span>
        </li></ul>
      </a-tab-pane>
      <a-tab-pane key="targets" tab="项目月度目标">
        <a-button type="primary" @click="open('targets')">{{ titles.targets }}</a-button>
        <a-empty v-if="!current.targets.length" description="本月尚未填报月度目标" />
        <ul v-else class="business-list"><li v-for="row in current.targets" :key="row.id">
          <div class="business-actions"><strong>目标版本 {{ row.revision_no }}</strong><a-tag :color="row.status_code === 'CONFIRMED' ? 'green' : undefined">{{ status[row.status_code] }}</a-tag>
            <a-popconfirm v-if="row.id === latestBudget?.id && row.status_code === 'DRAFT'" title="确认本版月度目标及目标分解？" ok-text="确认" cancel-text="返回" @confirm="confirm(row)">
              <a-button type="link" size="small" :loading="confirming === row.id">确认月度目标</a-button></a-popconfirm></div>
          <div>GSV {{ formatDecimal(row.target_gsv) }} 元 · 结款 {{ formatDecimal(row.target_settlement) }} 元 · ROI {{ formatDecimal(row.target_roi) }} 倍</div>
          <div v-if="row.day_weight_basis" class="muted">业务日权重拆分 · 尾差归属 {{ row.day_weight_basis.tail_day }}</div>
          <details v-for="item in row.scope_weight_suggestions" :key="item.basis.scope_code" class="weight-history">
            <summary>{{ objectWeightLabels[item.basis.scope_code] }}权重拆分 · 尾差归属 {{ item.items.find(line => line.object_id === item.basis.tail_id)?.label }}</summary>
            <ul>
              <li v-for="line in item.items" :key="line.object_id">{{ line.label }} · 权重 {{ formatDecimal(line.weight) }}<span v-if="line.target_gsv != null"> · GSV {{ formatDecimal(line.target_gsv) }} 元</span><span v-if="line.target_settlement != null"> · 结款 {{ formatDecimal(line.target_settlement) }} 元</span></li>
            </ul>
          </details>
          <div v-if="row.change_reason" class="muted">{{ row.change_reason }}</div>
          <details v-if="row.breakdowns.length"><summary>查看目标分解（{{ row.breakdowns.length }}）</summary><ul>
            <li v-for="(line, index) in row.breakdowns" :key="index">{{ current.breakdown_scopes.find(item => item.value === line.target_scope_code)?.label }} · {{ line.business_date ?? line.room_name ?? line.member_name ?? '待确认' }}<span v-if="line.business_date && line.member_name"> · {{ line.member_name }}</span> · {{ current.breakdown_metrics.find(item => item.value === line.metric_code)?.label }} {{ formatDecimal(line.target_value, { empty: '待确认' }) }}<span v-if="line.basis_note"> · {{ line.basis_note }}</span></li></ul></details>
        </li></ul>
      </a-tab-pane>
    </a-tabs>
  </section>
  <a-empty v-else-if="!busy && !error" description="请先创建品牌项目" />

  <a-modal :open="!!mode" :title="mode ? titles[mode] : ''" :ok-text="mode === 'end' ? '确认结束项目' : '保存登记'"
           :width="mode === 'targets' && hasWeightEditors ? 760 : undefined" wrap-class-name="business-dialog"
           cancel-text="取消" :confirm-loading="saving" :mask-closable="false" :keyboard="!saving && !budgetRefreshing"
           :ok-button-props="{ disabled: mode === 'targets' && (budgetNeedsRefresh || budgetRefreshing || needsWeightAdoption) }"
           @ok="save" @cancel="!saving && !budgetRefreshing && (mode = undefined)">
    <a-alert v-if="formError" type="error" :message="formError" class="business-alert" show-icon role="alert" />
    <div v-if="mode === 'targets' && budgetNeedsRefresh" class="business-actions business-alert">
      <a-button :loading="budgetRefreshing" :disabled="saving" @click="refreshBudget">重新读取最新目标</a-button>
    </div>
    <a-alert v-if="mode === 'targets' && budgetRefreshNotice" type="info" class="business-alert" show-icon role="status"
      :message="budgetRefreshNotice + (needsWeightAdoption ? '请重新预览并采用目标建议。' : '')" />
    <a-form layout="vertical" :disabled="saving || budgetRefreshing" :colon="false" @finish="save">
      <div class="business-grid">
        <a-form-item v-for="field in fields" :key="field.key" :label="field.label" :html-for="`lifecycle-${field.key}`" :required="field.required" :class="{ wide: field.kind === 'area' }">
          <a-select v-if="field.options" :id="`lifecycle-${field.key}`" :value="draft[field.key] ?? undefined" :options="field.options"
                    :mode="field.multi ? 'multiple' : undefined" :allow-clear="!field.required" :get-popup-container="popupContainer"
                    show-search option-filter-prop="label" @update:value="(value: Value) => updateDraft(field.key, value)" />
          <a-textarea v-else-if="field.kind === 'area'" :id="`lifecycle-${field.key}`" :value="String(draft[field.key] ?? '')" :rows="2" :maxlength="4000"
                      @update:value="(value: string) => updateDraft(field.key, value)" />
          <a-input v-else :id="`lifecycle-${field.key}`" :value="String(draft[field.key] ?? '')" :type="field.kind === 'date' || field.kind === 'datetime-local' ? field.kind : 'text'"
                   :step="field.kind === 'datetime-local' ? 1 : undefined" :inputmode="field.kind === 'decimal' ? 'decimal' : undefined"
                   @update:value="(value: string) => updateDraft(field.key, value)" />
        </a-form-item>
      </div>
      <template v-if="mode === 'targets' && current">
        <p class="muted weight-intro">同一份项目月度目标可以按业务日、直播间和项目人员分别拆分，各维度的金额单独核对。ROI 只设月度目标。</p>
        <div class="business-actions">
          <a-button v-if="!weightMode" :disabled="!current.valid_budget_days" @click="weightMode = true">按业务日权重拆分</a-button>
          <template v-for="key in objectScopes" :key="key">
            <a-button v-if="!objectWeights[key].open" @click="objectWeights[key].open = true">按{{ objectWeightLabels[key] }}权重拆分</a-button>
          </template>
        </div>
        <section v-if="weightMode" class="breakdown-row" aria-labelledby="budget-day-weights">
          <div class="business-actions">
            <h2 id="budget-day-weights" class="weight-heading">业务日权重</h2>
            <a-button type="link" size="small" @click="closeWeightMode">返回手工分解</a-button>
          </div>
          <p class="muted">GSV 保留六位小数，结款保留两位小数。各日先向下取整，尾差归入所选业务日。ROI 不按日拆分。</p>
          <div v-for="(row, index) in dayWeights" :key="row.key" class="weight-input-row">
            <a-form-item :label="`权重业务日 ${index + 1}`" :html-for="`target-weight-day-${row.key}`" required>
              <a-input :id="`target-weight-day-${row.key}`" v-model:value="row.business_date" type="date"
                :min="current.valid_budget_days?.date_from" :max="current.valid_budget_days?.date_to" />
            </a-form-item>
            <a-form-item :label="`业务日权重 ${index + 1}`" :html-for="`target-weight-value-${row.key}`" required>
              <a-input :id="`target-weight-value-${row.key}`" v-model:value="row.weight" inputmode="decimal" />
            </a-form-item>
            <a-button v-if="dayWeights.length > 1" type="link" size="small" danger
              :aria-label="`移除权重业务日 ${index + 1}`" @click="dayWeights.splice(index, 1)">移除</a-button>
          </div>
          <a-button size="small" class="weight-add" :disabled="dayWeights.length >= 31" @click="dayWeights.push(newWeightDay())">添加权重业务日</a-button>
          <a-form-item label="尾差归属业务日" html-for="target-tail-day" required>
            <a-select id="target-tail-day" v-model:value="tailDay" aria-label="尾差归属业务日"
              :options="tailDays" :get-popup-container="popupContainer" placeholder="从已选业务日中选择" />
          </a-form-item>
          <a-alert v-if="suggestionError" type="error" :message="suggestionError" class="business-alert" role="alert" show-icon />
          <div class="business-actions">
            <a-button :loading="suggestionLoading" :disabled="budgetNeedsRefresh || budgetRefreshing" @click="previewWeights">预览目标建议</a-button>
            <a-button v-if="suggestion && !adopted" type="primary" @click="adopted = suggestion">采用目标建议</a-button>
            <a-tag v-if="adopted" color="success">已采用目标建议</a-tag>
          </div>
          <section v-if="suggestion" class="business-table weight-result" aria-label="业务日目标建议">
            <p class="muted">权重合计 {{ formatDecimal(suggestion.total_weight) }}。采用建议会替换同指标的业务日明细，其他手工明细保留。</p>
            <a-table row-key="business_date" :columns="suggestionColumns" :data-source="suggestion.days" :pagination="false" size="small" :scroll="{ x: 552 }">
              <template #bodyCell="{ column, record, text }">
                <template v-if="column.key === 'day'">
                  <strong>{{ record.business_date }}</strong><br v-if="record.business_date === suggestion.basis.tail_day">
                  <span v-if="record.business_date === suggestion.basis.tail_day" class="muted">尾差归属</span>
                </template>
                <template v-else>
                  <span>{{ formatDecimal(text, { empty: '未登记' }) }}</span>
                  <div v-if="column.key === 'gsv' && record.gsv_tail && record.gsv_tail !== '0.000000'" class="muted">含尾差 {{ formatDecimal(record.gsv_tail) === '0.00' ? '不足 0.01' : formatDecimal(record.gsv_tail) }} 元</div>
                  <div v-if="column.key === 'settlement' && record.settlement_tail && record.settlement_tail !== '0.00'" class="muted">含尾差 {{ formatDecimal(record.settlement_tail) }} 元</div>
                </template>
              </template>
            </a-table>
            <p v-if="suggestion.target_roi != null" class="muted">月度 ROI {{ formatDecimal(suggestion.target_roi) }} 倍</p>
          </section>
        </section>
        <template v-for="key in objectScopes" :key="key">
          <TargetObjectWeights v-if="objectWeights[key].open" :scope="key" :choices="objectChoices[key]" :limit="objectLimit"
            :rows="objectWeights[key].rows" :tail-id="objectWeights[key].tailId" :result="objectWeights[key].result"
            :adopted="!!objectWeights[key].adopted" :loading="objectWeights[key].loading" :disabled="budgetNeedsRefresh || budgetRefreshing"
            :error="objectWeights[key].error" @update-row="setObjectRows(key, objectWeights[key].rows.map(row => row.key === $event.key ? $event : row))"
            @update-tail="setObjectTail(key, $event)" @add="setObjectRows(key, [...objectWeights[key].rows, newObjectWeight()])"
            @remove="setObjectRows(key, objectWeights[key].rows.filter(row => row.key !== $event))" @close="closeObjectWeights(key)"
            @preview="previewObjectWeights(key)" @adopt="objectWeights[key].adopted = objectWeights[key].result" />
        </template>
        <div v-for="({ line, index }) in visibleManualBreakdowns" :key="index" class="breakdown-row">
          <div class="business-actions"><strong>分解明细 {{ index + 1 }}</strong><a-button type="link" size="small" @click="breakdowns.splice(index, 1)">移除此行</a-button></div>
          <div class="business-grid">
            <a-form-item label="分解范围" :html-for="`breakdown-scope-${index}`"><a-select :id="`breakdown-scope-${index}`" v-model:value="line.target_scope_code"
              :options="current.breakdown_scopes.filter(item => !replacedMetrics(String(item.value)).includes(line.metric_code))" :get-popup-container="popupContainer" /></a-form-item>
            <a-form-item label="指标" :html-for="`breakdown-metric-${index}`"><a-select :id="`breakdown-metric-${index}`" v-model:value="line.metric_code"
              :options="current.breakdown_metrics.filter(item => !replacedMetrics(line.target_scope_code).includes(String(item.value)))" :get-popup-container="popupContainer" /></a-form-item>
            <a-form-item v-if="['DAY', 'EMPLOYEE_DAY'].includes(line.target_scope_code)" label="分解业务日" :html-for="`breakdown-day-${index}`"><a-input :id="`breakdown-day-${index}`" v-model:value="line.business_date" type="date" /></a-form-item>
            <a-form-item v-if="line.target_scope_code === 'ROOM'" label="分解直播间" :html-for="`breakdown-room-${index}`" required><a-select :id="`breakdown-room-${index}`" v-model:value="line.project_room_id" :options="manualRoomOptions" :get-popup-container="popupContainer" /></a-form-item>
            <a-form-item v-if="['EMPLOYEE', 'EMPLOYEE_DAY'].includes(line.target_scope_code)" label="项目成员" :html-for="`breakdown-member-${index}`"><a-select :id="`breakdown-member-${index}`" v-model:value="line.member_id" :options="named(current.member_options)" :get-popup-container="popupContainer" /></a-form-item>
            <a-form-item label="分解目标值" :html-for="`breakdown-value-${index}`"><a-input :id="`breakdown-value-${index}`" v-model:value="line.target_value" inputmode="decimal" /></a-form-item>
            <a-form-item label="权重" :html-for="`breakdown-weight-${index}`"><a-input :id="`breakdown-weight-${index}`" v-model:value="line.weight" inputmode="decimal" /></a-form-item>
            <a-form-item class="wide" label="分解依据" :html-for="`breakdown-note-${index}`"><a-input :id="`breakdown-note-${index}`" v-model:value="line.basis_note" /></a-form-item>
          </div>
        </div>
        <a-button :disabled="breakdownCount >= 366" @click="addManualBreakdown">添加手工分解</a-button>
      </template>
    </a-form>
  </a-modal>
</template>

<style scoped>
.wide { grid-column: 1 / -1; }
.breakdown-row { padding-top: 12px; margin-top: 8px; border-top: 1px solid var(--line); }
.weight-intro, .weight-history { overflow-wrap: anywhere; }
.breakdown-row :deep(.weight-heading) { margin: 0; font-size: 15px; font-weight: 600; }
.breakdown-row :deep(.weight-input-row) { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto; align-items: baseline; gap: 8px; }
.breakdown-row :deep(.weight-add) { margin-bottom: 12px; }
.breakdown-row :deep(.weight-result) { margin-top: 12px; }
.breakdown-row :deep(.weight-result > p:last-child) { margin-top: 8px; }
.breakdown-row :deep(.source-period) { margin-top: 4px; overflow-wrap: anywhere; }
@media (max-width: 600px) {
  .breakdown-row :deep(.weight-input-row) { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .breakdown-row :deep(.weight-input-row .ant-btn) { justify-self: start; margin-bottom: 12px; }
}
.business-list > li { overflow-wrap: anywhere; }
summary { cursor: pointer; }
</style>
