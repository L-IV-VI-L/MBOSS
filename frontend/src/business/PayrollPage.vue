<script setup lang="ts">
/** 按批次处理试算、应发、财务反馈、实发和封账。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import EmployeeMonthPayroll from './EmployeeMonthPayroll.vue'
import PayrollMonthPayment from './PayrollMonthPayment.vue'
import PayrollBatchCoverage from './PayrollBatchCoverage.vue'
import PayrollBatchReconciliation from './PayrollBatchReconciliation.vue'
import PayrollGrossHandoff from './PayrollGrossHandoff.vue'
import PayrollNetArchive from './PayrollNetArchive.vue'
import PayrollSlipDialog from './PayrollSlipDialog.vue'
import PayrollSourceReadiness from './PayrollSourceReadiness.vue'
import PayrollTaxImport from './PayrollTaxImport.vue'
import RoleMergeReview from './RoleMergeReview.vue'
import { type RoleMergePolicy, type RoleMergeRequest, type RoleMergeRun, roleMergeKey } from './role-merge'
import './records.css'

const base = '/api/preview/payroll/'
interface Option { id: number; label: string; employment_id?: number; employee_id?: number; status_code?: string }
interface Batch extends Option {
  closed: boolean; current: boolean; kind: string; batch_code: string
  business_period_start: string; business_period_end: string
}
interface Adjustment extends Option {
  category: string; amount: string; reason: string; job_label: string; original_label: string | null; current: boolean
  needs_review: boolean
}
interface AdjustmentSource extends Option { date: string; suggested_amount: string | null; previous_id: number | null }
interface PayrollRow {
  id: number; batch_id: number; employee_id: number; employee_name: string; employee_no: string | null; status_code: string
  gross_amount: string | null; net_amount: string | null; gross_fingerprint: string | null; latest_tax_id: number | null
  incomplete_reason: string; payment_status: string | null
  attendance_live_evidence_needs_review: boolean
}
interface PerformanceOption extends Option {
  project_room_id: number | null; project_room_label: string | null; role_merge_policy: RoleMergePolicy | null
  business_period_start: string | null; business_period_end: string | null
}
interface Context { jobs: Option[]; batches: Batch[]; attendance: Option[]; performance: PerformanceOption[]; adjustments: Adjustment[]; socials: Option[]; rows: PayrollRow[] }
interface WageSegment {
  wage_standard_id: number; valid_from: string; valid_to: string; standard_version: number; standard_source: string
  standard_prorated_base: string | null; standard_fixed_amount: string | null
}
interface WageContext { segments: WageSegment[]; unit: string; required_units: string; credited_units: string }
const wageIssues = {
  attendance_live_evidence_changed: '出勤采用的实播场次或参与段已更正，请更正并确认出勤。',
  wage_segments_changed: '出勤期间的工资标准已有变化，请在新批次版本重新试算。',
  wage_segment_attendance_mismatch: '分段出勤合计与确认的月度出勤不一致。',
  wage_segment_review_required: '请逐段核定金额、出勤和依据。工资版本变化后请重新读取。',
  wage_segment_zero_required: '应出勤为零的工资段须另行核定。',
  wage_attendance_policy_unresolved: '请先确认工资标准的出勤折算方式。',
}
type WageValidation = { wage_validation: keyof typeof wageIssues }
type RoleGroupValidation = { role_group_validation: string; role_group_message: string }
interface RoleGroupPreview { items: RoleMergeRun[]; preview_token: string }
interface PerformanceDelta {
  original_label: string; original_item_id: number; original_revision: number; original_input_id: number
  original_amount: string; baseline_item_id: number; baseline_amount: string; revised_item_id: number
  revised_revision: number; revised_input_id: number; revised_amount: string; delta: string
  business_period_start: string; business_period_end: string; pending_id: number | null; pending_is_current: boolean
  waiting_for_payroll: boolean; manual_corrections: number; can_record: boolean
}
interface RoleGroupCorrectionAmounts {
  original: RoleMergeRun; current: RoleMergeRun
  original_amount: string; baseline_amount: string; revised_amount: string; delta_amount: string
}
interface RoleGroupDelta extends RoleGroupCorrectionAmounts {
  preview_token: string; minimum_period_month: string
  pending_id: number | null; pending_is_current: boolean; waiting_for_payroll: boolean
  manual_corrections: number; can_submit: boolean
}
interface AttendanceCorrectionAmounts {
  original_attendance_id: number; original_attendance_revision: number
  revised_attendance_id: number; revised_attendance_revision: number
  original_amount: string; baseline_amount: string; revised_amount: string
}
interface AttendanceDelta extends AttendanceCorrectionAmounts {
  original_line_id: number; original_payroll_id: number; delta_amount: string
  preview_token: string; minimum_period_month: string; pending_period_month?: string | null
  pending_id: number | null; pending_is_current: boolean; waiting_for_payroll: boolean
  manual_corrections: number; can_submit: boolean; can_void_pending: boolean
}
interface RecordedAttendanceCorrection extends AttendanceCorrectionAmounts {
  adjustment_id: number; original_line_id: number; baseline_attendance_id: number; wage_standard_id: number
  unit_code: string; required_units: string; credited_units: string; prorated_base: string; fixed_amount: string
  business_period_start: string; business_period_end: string; amount: string
}
interface SegmentEntry {
  required_units: string; credited_units: string; prorated_base: string; fixed_amount: string; source_reference: string
}
interface Details {
  record: PayrollRow
  lines: {
    code: string; amount: string; wage_standard_id: number | null
    source: { original_payroll_record_id?: number; original_period_month?: string; from?: string; to?: string
      original_performance_line_id?: number; revised_performance_item_id?: number
      original_attendance_line_id?: number; revised_attendance_id?: number; revised_attendance_revision?: number
      special_event_id?: number; special_event_revision?: number; violation_id?: number; violation_revision?: number
      violation_party_id?: number; violation_party_revision?: number }
    calculation: {
      required_units: string; credited_units: string; unit?: string; standard_amount: string
      fixed_amount: string; allocation_reference?: string | null
    } | null
  }[]
  handoff: { gross_fingerprint: string; gross_amount: string } | null
  performance_role_groups: RoleMergeRun[]
  role_group_corrections?: (RoleGroupCorrectionAmounts & { adjustment_id: number; original_line_id: number })[]
  attendance_corrections?: RecordedAttendanceCorrection[]
}
type Action = 'batch' | 'reviseBatch' | 'prepare' | 'adjustment' | 'performanceDelta' | 'roleGroupDelta' | 'attendanceDelta' | 'gross' | 'tax' | 'net' | 'payment' | 'close'
const labels: Record<Action, string> = {
  batch: '创建工资批次', reviseBatch: '更正批次', prepare: '试算应发', adjustment: '登记奖扣或补差', gross: '确认应发', tax: '登记财务税额',
  net: '确认实发', payment: '登记付款回执', close: '封账',
  performanceDelta: '登记绩效补差', roleGroupDelta: '登记角色组补差', attendanceDelta: '登记出勤补差',
}
const codes: Record<string, string> = { ATTENDANCE: '出勤工资', PERFORMANCE: '绩效', REWARD: '奖励', PENALTY: '扣罚', OTHER_PENALTY: '其他扣罚', BUSINESS: '经营调整', CORRECTION: '补差' }
const columns = [
  { key: 'person', title: '员工及任用', width: 180 }, { key: 'gross', title: '应发（元）', width: 120 },
  { key: 'net', title: '实发（元）', width: 120 }, { key: 'status', title: '进度', width: 165 },
  { key: 'payment', title: '财务付款回执', width: 125 }, { key: 'actions', title: '操作', width: 275 },
]
const month = ref('')
const readinessDialog = ref<InstanceType<typeof PayrollSourceReadiness>>()
const today = ref('')
const context = ref<Context>()
const batchId = ref<number>()
const appliedMonth = ref('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const notice = ref('')
const action = ref<Action>()
const selected = ref<PayrollRow>()
const details = ref<Details>()
const detailRow = ref<PayrollRow>()
const slipPayrollId = ref<number>()
let loadVersion = 0

function empty() {
  return { batchCode: '', start: '', end: '', employment: undefined as number | undefined, attendance: undefined as number | undefined,
    performance: [] as number[], adjustments: [] as number[], basis: '', roleGroups: [] as string[], roleGroupBasis: '',
    category: 'REWARD', amount: '', source: '', version: '1',
    social: undefined as number | undefined, tax: '', payment: 'PAID', occurredAt: '', correction: '', reason: '',
    batchKind: 'REGULAR', originalMonth: '', originalPayroll: undefined as number | undefined,
    deltaLine: undefined as number | undefined, deltaPostingMonth: '', replacePending: false,
    adjustmentKind: 'MANUAL' as 'MANUAL' | 'SPECIAL' | 'VIOLATION', adjustmentSource: undefined as number | undefined,
    replaceAdjustment: false }
}
const form = reactive(empty())
const batch = computed(() => context.value?.batches.find(row => row.id === batchId.value))
const supplement = computed(() => batch.value?.kind === 'SUPPLEMENT')
const correcting = computed(() => action.value === 'adjustment' && form.category === 'CORRECTION')
const linkedAdjustment = computed(() => action.value === 'adjustment' && !correcting.value && form.adjustmentKind !== 'MANUAL')
const adjustmentSources = ref<AdjustmentSource[]>([])
const adjustmentSourceLoading = ref(false)
const adjustmentSourceError = ref('')
const selectedAdjustmentSource = computed(() => adjustmentSources.value.find(item => item.id === form.adjustmentSource))
const active = computed(() => !!context.value && month.value === appliedMonth.value)
const editable = computed(() => active.value && !!batch.value?.current && !batch.value.closed)
const rows = computed(() => active.value ? context.value?.rows.filter(row => row.batch_id === batchId.value) ?? [] : [])
const payrollAdjustments = computed(() => active.value ? context.value?.adjustments ?? [] : [])
const originalPayrolls = ref<Option[]>([])
const historyLoading = ref(false)
const historyError = ref('')
const deltaLines = ref<Option[]>([])
const deltaReview = ref<PerformanceDelta | RoleGroupDelta | AttendanceDelta>()
const deltaLoading = ref(false)
const deltaError = ref('')
const deltaRead = ref(0)
const deltaListRead = ref(0)
const deltaKind = computed(() => action.value === 'roleGroupDelta' ? 'role-group-corrections'
  : action.value === 'performanceDelta' ? 'performance-corrections'
    : action.value === 'attendanceDelta' ? 'attendance-corrections' : undefined)
const checkingDelta = computed(() => !!deltaKind.value)
const roleGroupDelta = computed(() => deltaReview.value && 'original' in deltaReview.value ? deltaReview.value : undefined)
const itemDelta = computed(() => deltaReview.value && 'can_record' in deltaReview.value ? deltaReview.value : undefined)
const attendanceDelta = computed(() => deltaReview.value && 'original_attendance_id' in deltaReview.value ? deltaReview.value : undefined)
const deltaPostingMonth = computed(() => action.value === 'attendanceDelta' ? form.deltaPostingMonth : appliedMonth.value)
const deltaMinimumMonth = computed(() => (attendanceDelta.value ?? roleGroupDelta.value)?.minimum_period_month.slice(0, 7))
const deltaMonthTooEarly = computed(() => !!deltaMinimumMonth.value && !!deltaPostingMonth.value &&
  deltaPostingMonth.value < deltaMinimumMonth.value)
const deltaServiceAllowsSubmit = computed(() => attendanceDelta.value
  ? attendanceDelta.value.can_submit && !attendanceDelta.value.pending_is_current
  : roleGroupDelta.value?.can_submit ?? itemDelta.value?.can_record ?? false)
const canRecordDelta = computed(() => !!deltaPostingMonth.value && !deltaMonthTooEarly.value && deltaServiceAllowsSubmit.value)
const deltaOriginalLabel = computed(() => action.value === 'attendanceDelta' ? '原工资采用的出勤明细'
  : action.value === 'roleGroupDelta' ? '原工资采用的角色组' : '原工资采用的绩效明细')
const attendanceUnitLabels: Record<string, string> = { DAY: '天', HOUR: '小时', SESSION: '场' }

function signedAmount(value: string) {
  return /^(?:[+-]|0\.00$)/.test(value) ? value : `+${value}`
}

const wageContext = ref<WageContext>()
const wageLoading = ref(false)
const wageError = ref('')
const segmentEntries = ref<SegmentEntry[]>([])
const isRegularTrial = computed(() => action.value === 'prepare' && !supplement.value)
const isSegmented = computed(() => (wageContext.value?.segments.length ?? 0) > 1)
const groupedPerformance = computed(() => {
  const groups = new Map<string, { value: string; label: string; scope: Omit<RoleMergeRequest, 'basis'> }>()
  const current = batch.value
  if (!current || !form.employment) return groups
  for (const row of context.value?.performance ?? []) {
    const policy = row.role_merge_policy
    const start = row.business_period_start, end = row.business_period_end
    if (!policy || row.employment_id !== form.employment || !start || !end ||
      start < current.business_period_start || end > current.business_period_end) continue
    const value = `${roleMergeKey(policy)}:${start}:${end}`
    groups.set(value, { value, label: `${policy.policy_code} · V${policy.policy_revision} · ${row.project_room_label} · ${start} 至 ${end}`,
      scope: { ...policy, business_period_start: start, business_period_end: end } })
  }
  return groups
})
const roleGroupRequest = computed(() => {
  const basis = form.roleGroupBasis.trim()
  if (!isRegularTrial.value || !batchId.value || !form.employment || !form.roleGroups.length || !basis) return
  const groups = form.roleGroups.map(key => groupedPerformance.value.get(key)?.scope)
  if (groups.some(group => !group)) return
  return { batch_id: batchId.value, employment_id: form.employment,
    performance_role_groups: groups.flatMap(group => group ? [{ ...group, basis }] : []) }
})
const roleGroupPreview = ref<RoleGroupPreview>()
const roleGroupLoading = ref(false)
const roleGroupError = ref('')
let roleGroupRequestVersion = 0
const adjustmentOptions = computed(() => payrollAdjustments.value.filter(item => item.current && item.status_code === 'CONFIRMED' &&
  (!supplement.value || item.category === 'CORRECTION')))
const prepareJobs = computed(() => {
  if (!supplement.value) return context.value?.jobs ?? []
  const jobs = new Map<number, Option>()
  for (const item of adjustmentOptions.value) if (item.employment_id) {
    jobs.set(item.employment_id, { id: item.employment_id, label: item.job_label })
  }
  return [...jobs.values()]
})
const byOption = (rows: Option[] = []) => rows.map(item => ({ value: item.id, label: item.label }))
const byJob = (rows: Option[] = []) => byOption(rows.filter(item => item.employment_id === form.employment))
const popup = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const nextMonth = (value: string) => {
  const [year, month] = value.split('-').map(Number)
  return new Date(Date.UTC(year!, month!, 1)).toISOString().slice(0, 10)
}

async function reload() {
  if (!month.value) return
  const id = ++loadVersion
  const currentMonth = month.value
  loading.value = true
  error.value = ''
  try {
    const result = await request<Context>(`${base}?period_month=${currentMonth}-01`)
    if (id !== loadVersion) return
    context.value = result
    appliedMonth.value = currentMonth
    if (!result.batches.some(row => row.id === batchId.value)) batchId.value = result.batches[0]?.id
  } catch (failure) {
    if (id === loadVersion) error.value = errorMessage(failure)
  } finally { if (id === loadVersion) loading.value = false }
}
watch(month, reload)
watch(roleGroupRequest, () => {
  ++roleGroupRequestVersion
  roleGroupPreview.value = undefined
  roleGroupLoading.value = false
  roleGroupError.value = ''
})
onMounted(async () => {
  try {
    const catalog = await request<{ today: string }>('/api/preview/options/')
    today.value = catalog.today
    month.value = catalog.today.slice(0, 7)
  } catch (failure) { error.value = errorMessage(failure) }
})

function open(type: Action, record?: PayrollRow) {
  formError.value = ''
  notice.value = ''
  Object.assign(form, empty(), { start: `${appliedMonth.value}-01`, end: nextMonth(appliedMonth.value),
    originalMonth: appliedMonth.value, occurredAt: `${today.value}T12:00` })
  selected.value = record
  action.value = type
}

watch([linkedAdjustment, () => form.employment, () => form.adjustmentKind], async ([enabled, employment, kind], _, onCleanup) => {
  adjustmentSources.value = []
  form.adjustmentSource = undefined
  adjustmentSourceError.value = ''
  adjustmentSourceLoading.value = false
  if (!enabled || !employment) return
  let current = true
  onCleanup(() => { current = false })
  const query = new URLSearchParams({ employment_id: String(employment), period_month: `${appliedMonth.value}-01` })
  adjustmentSourceLoading.value = true
  try {
    const result = await request<{ special: AdjustmentSource[]; violations: AdjustmentSource[] }>(`${base}adjustments/sources/?${query}`)
    if (current) adjustmentSources.value = kind === 'SPECIAL' ? result.special : result.violations
  } catch (failure) {
    if (current) adjustmentSourceError.value = errorMessage(failure)
  } finally {
    if (current) adjustmentSourceLoading.value = false
  }
})
watch(() => form.adjustmentSource, () => { form.replaceAdjustment = false })

watch([correcting, () => form.originalMonth], async ([enabled, originalMonth], _, onCleanup) => {
  originalPayrolls.value = []
  form.originalPayroll = undefined
  historyError.value = ''
  historyLoading.value = false
  if (!enabled || !originalMonth) return
  let current = true
  onCleanup(() => { current = false })
  historyLoading.value = true
  try {
    const result = await request<{ items: Option[] }>(`${base}history/?period_month=${originalMonth}-01`)
    if (current) originalPayrolls.value = result.items
  } catch (failure) {
    if (current) historyError.value = errorMessage(failure)
  } finally {
    if (current) historyLoading.value = false
  }
})

watch([deltaKind, () => form.originalMonth, deltaListRead], async ([kind, originalMonth], _, onCleanup) => {
  form.deltaLine = undefined
  deltaReview.value = undefined
  deltaLines.value = []
  deltaError.value = ''
  deltaLoading.value = false
  if (!kind || !originalMonth) return
  let current = true
  onCleanup(() => { current = false })
  deltaLoading.value = true
  try {
    const result = await request<{ items: Option[] }>(`${base}${kind}/?period_month=${originalMonth}-01`)
    if (current) deltaLines.value = result.items
  } catch (failure) {
    if (current) deltaError.value = errorMessage(failure)
  } finally {
    if (current) deltaLoading.value = false
  }
})

watch([() => form.deltaLine, deltaRead], async ([lineId], _, onCleanup) => {
  deltaReview.value = undefined
  form.replacePending = false
  const kind = deltaKind.value
  if (!kind || !lineId) return
  let current = true
  onCleanup(() => { current = false })
  deltaError.value = ''
  deltaLoading.value = true
  try {
    const reviewPath = kind === 'performance-corrections' ? `${lineId}/` : `${lineId}/review/`
    const result = await request<PerformanceDelta | RoleGroupDelta | AttendanceDelta | RoleGroupValidation>(`${base}${kind}/${reviewPath}`)
    if (!current) return
    if ('role_group_validation' in result) deltaError.value = result.role_group_message
    else deltaReview.value = result
  } catch (failure) {
    if (current) deltaError.value = errorMessage(failure)
  } finally {
    if (current) deltaLoading.value = false
  }
})
watch(() => form.deltaPostingMonth, () => { form.replacePending = false })

watch([isRegularTrial, batchId, () => form.employment, () => form.attendance],
  async ([enabled, selectedBatch, employment, attendance], _, onCleanup) => {
    wageContext.value = undefined
    segmentEntries.value = []
    wageError.value = ''
    wageLoading.value = false
    if (!enabled || !selectedBatch || !employment || !attendance) return
    let current = true
    onCleanup(() => { current = false })
    wageLoading.value = true
    try {
      const query = new URLSearchParams({
        batch_id: String(selectedBatch), employment_id: String(employment), attendance_id: String(attendance),
      })
      const result = await request<WageContext | WageValidation>(`${base}wage-segments/?${query}`)
      if (!current) return
      if ('wage_validation' in result) {
        wageError.value = wageIssues[result.wage_validation]
        return
      }
      wageContext.value = result
      if (result.segments.length > 1) segmentEntries.value = result.segments.map(() => ({
        required_units: '', credited_units: '', prorated_base: '', fixed_amount: '', source_reference: '',
      }))
    } catch (failure) {
      if (current) wageError.value = errorMessage(failure)
    } finally {
      if (current) wageLoading.value = false
    }
  })

function selectedAllocations() {
  return wageContext.value?.segments.map((segment, index) => {
    const entry = segmentEntries.value[index]
    if (!entry || !entry.required_units.trim() || !entry.credited_units.trim() || !entry.source_reference.trim() ||
      (segment.standard_prorated_base !== null && !entry.prorated_base.trim()) ||
      (segment.standard_fixed_amount !== null && !entry.fixed_amount.trim())) {
      throw new Error('请逐段填写出勤、核定金额和依据。确认为零的金额填写 0。')
    }
    return {
      wage_standard_id: segment.wage_standard_id, valid_from: segment.valid_from, valid_to: segment.valid_to,
      required_units: entry.required_units.trim(), credited_units: entry.credited_units.trim(),
      prorated_base: segment.standard_prorated_base !== null ? entry.prorated_base.trim() : null,
      fixed_amount: segment.standard_fixed_amount !== null ? entry.fixed_amount.trim() : null,
      source_reference: entry.source_reference.trim(),
    }
  })
}

function chooseJob() {
  form.attendance = undefined
  form.performance = []
  form.adjustments = []
  form.roleGroups = []
  form.roleGroupBasis = ''
}

async function previewRoleGroups() {
  const input = roleGroupRequest.value
  if (!input || roleGroupLoading.value || saving.value) return
  const version = ++roleGroupRequestVersion
  roleGroupLoading.value = true
  roleGroupError.value = ''
  roleGroupPreview.value = undefined
  try {
    const response = await request<RoleGroupPreview | RoleGroupValidation>(`${base}performance-role-groups/`, 'POST', input)
    if (version !== roleGroupRequestVersion) return
    if ('role_group_validation' in response) roleGroupError.value = response.role_group_message
    else roleGroupPreview.value = response
  } catch (failure) {
    if (version === roleGroupRequestVersion) roleGroupError.value = errorMessage(failure)
  } finally {
    if (version === roleGroupRequestVersion) roleGroupLoading.value = false
  }
}

function chooseAdjustmentKind(value: unknown) {
  if (value === 'VIOLATION') form.category = 'PENALTY'
}

function payload(type: Action, voidAttendancePending: boolean): [string, Record<string, unknown>] {
  const row = selected.value
  const period_month = `${appliedMonth.value}-01`
  const source = { source_record_key: form.source.trim(), source_version_key: form.version.trim() }
  if (type === 'batch') return ['batches/', { batch_code: form.batchCode.trim(), period_month,
    business_period_start: form.start, business_period_end: form.end, batch_kind_code: form.batchKind }]
  if (type === 'reviseBatch') {
    const prior = batch.value
    if (!prior || !form.reason.trim()) throw new Error('请填写本次批次更正原因。')
    return ['batches/', { batch_code: prior.batch_code, batch_kind_code: prior.kind, period_month,
      business_period_start: prior.business_period_start, business_period_end: prior.business_period_end,
      supersedes_id: prior.id, change_reason: form.reason.trim() }]
  }
  if (type === 'prepare') {
    if (!form.employment) throw new Error('请选择员工任用。')
    if (supplement.value && !form.adjustments.length) throw new Error('请选择已确认的历史补差。')
    if (isRegularTrial.value && (!form.attendance || !wageContext.value)) throw new Error('请选择已确认出勤并读取工资标准。')
    if (form.roleGroups.length && (!roleGroupRequest.value || !roleGroupPreview.value)) throw new Error('请先核对角色组采用明细。')
    return ['prepare/', { batch_id: batchId.value, employment_id: form.employment, attendance_id: form.attendance,
      performance_ids: form.performance, adjustment_ids: form.adjustments, performance_merge_basis: form.basis.trim(),
      performance_role_groups: roleGroupRequest.value?.performance_role_groups,
      performance_role_group_preview_token: roleGroupPreview.value?.preview_token,
      segment_allocations: isSegmented.value ? selectedAllocations() : undefined }]
  }
  if (type === 'adjustment') {
    const original = originalPayrolls.value.find(item => item.id === form.originalPayroll)
    const employment = correcting.value ? original?.employment_id : form.employment
    if (!employment) throw new Error(correcting.value ? '请选择已确认的原工资。' : '请选择调整所属的任用。')
    const details = { period_month, employment_id: employment, original_payroll_id: original?.id,
      category_code: form.category, amount: form.amount.trim(), reason: form.reason.trim() }
    if (!linkedAdjustment.value) return ['adjustments/', { ...source, ...details }]
    const origin = selectedAdjustmentSource.value
    if (!origin) throw new Error('请选择已确认的调整依据。')
    if (origin.previous_id && !form.replaceAdjustment) throw new Error('请确认更正原未计薪调整。')
    const field = form.adjustmentKind === 'SPECIAL' ? 'special_event_id' : 'violation_party_id'
    return ['adjustments/', { ...details, [field]: origin.id, supersedes_id: origin.previous_id ?? undefined }]
  }
  if (type === 'performanceDelta' || type === 'roleGroupDelta' || type === 'attendanceDelta') {
    if (type === 'attendanceDelta' && voidAttendancePending) {
      const review = attendanceDelta.value
      if (!review?.can_void_pending || !review.pending_id || !review.pending_period_month || !form.reason.trim()) {
        throw new Error('请核对原未入账补差并填写作废原因。')
      }
      return ['attendance-corrections/', {
        original_line_id: review.original_line_id, period_month: review.pending_period_month,
        reason: form.reason.trim(), preview_token: review.preview_token, replace_pending_id: review.pending_id, void_pending: true,
      }]
    }
    const review = deltaReview.value
    if (!review || !canRecordDelta.value || !form.deltaLine || !form.reason.trim() || (review.pending_id && !form.replacePending)) {
      throw new Error(type === 'attendanceDelta' ? '请核对原出勤、新版出勤与差额，填写补差说明后提交。'
        : '请核对原绩效、新版绩效与差额，填写补差说明后提交。')
    }
    return [`${deltaKind.value}/`, {
      original_line_id: form.deltaLine, period_month: `${deltaPostingMonth.value}-01`, reason: form.reason.trim(),
      ...('preview_token' in review ? { preview_token: review.preview_token } : { revised_item_id: review.revised_item_id }),
      replace_pending_id: review.pending_id ?? undefined,
    }]
  }
  if (type === 'close') return [`batches/${batchId.value}/close/`, {}]
  if (!row) throw new Error('请选择工资记录。')
  if (type === 'gross') return [`${row.id}/gross/`, {}]
  if (type === 'tax') return [`${row.id}/tax/`, { ...source, tax_amount: form.tax, gross_fingerprint: row.gross_fingerprint,
    supersedes_id: row.latest_tax_id ?? undefined, correction_reason: form.correction.trim() || undefined }]
  if (type === 'net') {
    if (!form.social) throw new Error('请选择已确认社保输入。')
    return [`${row.id}/net/`, { social_input_id: form.social, tax_input_id: row.latest_tax_id,
      personal_social_amount: form.amount.trim() || undefined, social_allocation_note: form.basis.trim() || undefined }]
  }
  return [`${row.id}/payment/`, { ...source, payment_status_code: form.payment, occurred_at: form.occurredAt,
    payment_amount: form.payment === 'PAID' ? form.amount.trim() : undefined }]
}

async function save(voidAttendancePending = false) {
  if (!action.value || saving.value || !active.value) return
  const type = action.value
  const postingMonth = voidAttendancePending ? attendanceDelta.value?.pending_period_month?.slice(0, 7) : deltaPostingMonth.value
  saving.value = true
  formError.value = ''
  try {
    const [path, body] = payload(type, voidAttendancePending)
    const result = await request<{ id?: number; status_code?: string } | WageValidation | RoleGroupValidation>(base + path, 'POST', body)
    if ('role_group_validation' in result) {
      formError.value = result.role_group_message
      if (type === 'prepare') roleGroupPreview.value = undefined
      if (type === 'roleGroupDelta') deltaRead.value += 1
      return
    }
    if ('wage_validation' in result) {
      formError.value = wageIssues[result.wage_validation]
      return
    }
    if (type === 'batch' || type === 'reviseBatch') batchId.value = result.id
    action.value = undefined
    notice.value = type === 'attendanceDelta' && result.status_code === 'VOID' ? '原未入账出勤补差已作废。'
      : type === 'roleGroupDelta' && result.status_code === 'VOID' ? '已撤销旧的未入账补差。'
      : type === 'attendanceDelta' ? '出勤补差已登记，请在入账月确认调整。' : labels[type] + '成功。'
    if (type === 'attendanceDelta' && postingMonth && postingMonth !== month.value) month.value = postingMonth
    else await reload()
  } catch (failure) {
    if (type === 'attendanceDelta' && failure instanceof ApiError && [400, 409].includes(failure.status)) {
      formError.value = '提交未完成。请按重新读取的差额复核入账月与来源，再提交。'
      deltaRead.value += 1
    } else formError.value = errorMessage(failure)
  }
  finally { saving.value = false }
}

async function confirmAdjustment(id: number) {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    await request(`${base}adjustments/${id}/confirm/`, 'POST', {})
    notice.value = '调整已确认，可在试算时选择。'
    await reload()
  } catch (failure) { error.value = errorMessage(failure) }
  finally { saving.value = false }
}

async function viewPayrollRecord(id: number) {
  error.value = ''
  try {
    const response = await request<Details>(`${base}${id}/`)
    detailRow.value = response.record
    details.value = response
  }
  catch (failure) { error.value = errorMessage(failure) }
}

function state(row: PayrollRow) {
  if (row.status_code === 'CONFIRMED') return '实发已确认'
  if (row.latest_tax_id) return '税额已回填'
  if (row.gross_fingerprint) return '应发已确认 · 待税额'
  if (row.attendance_live_evidence_needs_review) return '实播依据待复核'
  return row.status_code === 'DRAFT' ? '应发待复核' : '资料待补齐'
}
</script>

<template>
  <div class="page-heading"><h1>工资核算</h1></div>
  <a-alert v-if="error" class="business-alert" :message="error" type="error" show-icon />
  <a-alert v-if="notice" class="business-alert" :message="notice" type="success" show-icon role="status" />
  <a-form class="business-panel business-row" layout="vertical" @submit="reload">
    <a-form-item label="工资月份" html-for="payroll-month"><a-input id="payroll-month" v-model:value="month" type="month" /></a-form-item>
    <a-form-item label="工资批次" html-for="payroll-batch"><a-select id="payroll-batch" v-model:value="batchId"
      aria-label="工资批次" :options="byOption(context?.batches)" :disabled="!active" placeholder="选择现有批次" /></a-form-item>
    <a-button html-type="submit" :loading="loading">刷新</a-button>
    <a-button type="primary" :disabled="!active" @click="open('batch')">创建工资批次</a-button>
    <EmployeeMonthPayroll :month="appliedMonth" :disabled="!active || loading" />
  </a-form>

  <PayrollMonthPayment :month="active ? appliedMonth : ''" />
  <section class="business-panel business-table" aria-label="工资结果">
    <div class="business-actions payroll-actions">
      <a-button type="primary" :disabled="!editable || !prepareJobs.length" @click="open('prepare')">试算应发</a-button>
      <a-button v-if="editable && rows.length && !rows.some(row => row.payment_status === '已付款')" @click="open('reviseBatch')">更正批次</a-button>
      <a-button :disabled="!editable || !rows.length" @click="open('close')">封账</a-button>
      <PayrollBatchReconciliation v-if="active && batch" :batch-id="batch.id" :batch-label="batch.label" />
      <PayrollBatchCoverage v-if="active && batch" :batch-id="batch.id" :batch-label="batch.label"
        @review="(id, label) => readinessDialog?.openForEmployment(id, label)" @payroll="viewPayrollRecord" />
      <PayrollSourceReadiness v-if="active && batch" ref="readinessDialog" :batch-id="batch.id" :batch-label="batch.label" />
      <PayrollGrossHandoff v-if="active && batch" :batch-id="batch.id" :batch-label="batch.label" />
      <PayrollNetArchive v-if="active && batch" :batch-id="batch.id" :batch-label="batch.label" />
      <PayrollTaxImport v-if="active && batch && batch.status_code !== 'VOID'" :batch-id="batch.id" :batch-label="batch.label"
        :historical="!batch.current" @imported="reload" />
      <a-tag v-if="batch?.closed" color="success">已封账</a-tag>
      <span v-else-if="!batch" class="muted">先创建或选择工资批次。</span>
      <span v-else-if="supplement && !prepareJobs.length" class="muted">先登记并确认本月历史补差。</span>
    </div>
    <a-table row-key="id" :columns="columns" :data-source="rows" :loading="loading" :pagination="false"
      :scroll="{ x: 980 }" :locale="{ emptyText: '当前批次暂无工资结果' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'person'"><strong>{{ record.employee_name }}</strong><br>{{ record.employee_no ?? '任用待匹配' }}</template>
        <span v-else-if="column.key === 'gross'">{{ record.gross_amount ?? '待试算' }}</span>
        <span v-else-if="column.key === 'net'">{{ record.net_amount ?? '待确认' }}</span>
        <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'CONFIRMED' ? 'success' : record.attendance_live_evidence_needs_review ? 'orange' : 'default'">{{ state(record) }}</a-tag>
        <span v-else-if="column.key === 'payment'">{{ record.payment_status ?? '暂无回执' }}</span>
        <div v-else-if="column.key === 'actions'" class="business-actions">
          <a-button type="link" size="small" @click="viewPayrollRecord(record.id)">查看依据</a-button>
          <a-button v-if="record.status_code === 'CONFIRMED' && batch?.status_code !== 'VOID'" type="link" size="small"
            @click="slipPayrollId = record.id">工资核对单</a-button>
          <a-button v-if="editable && !record.gross_fingerprint && record.gross_amount !== null" type="link" size="small"
            :disabled="record.attendance_live_evidence_needs_review" @click="open('gross', record)">确认应发</a-button>
          <a-button v-if="record.gross_fingerprint && record.status_code !== 'CONFIRMED'" type="link" size="small" @click="open('tax', record)">登记财务税额</a-button>
          <a-button v-if="editable && record.latest_tax_id && record.status_code !== 'CONFIRMED'" type="link" size="small" @click="open('net', record)">确认实发</a-button>
          <a-button v-if="record.status_code === 'CONFIRMED' && !record.payment_status" type="link" size="small" @click="open('payment', record)">登记付款回执</a-button>
        </div>
      </template>
    </a-table>
  </section>
  <PayrollSlipDialog :payroll-id="slipPayrollId" @close="slipPayrollId = undefined" />

  <section class="business-panel" aria-label="工资级调整">
    <div class="business-actions">
      <h2>工资级调整</h2>
      <a-button :disabled="!active" @click="open('adjustment')">登记奖扣或补差</a-button>
      <a-button :disabled="!active" @click="open('performanceDelta')">核对绩效差额</a-button>
      <a-button :disabled="!active" @click="open('roleGroupDelta')">核对角色组差额</a-button>
      <a-button :disabled="!active" @click="open('attendanceDelta')">核对出勤差额</a-button>
    </div>
    <ul v-if="payrollAdjustments.length" class="business-list">
      <li v-for="item in payrollAdjustments" :key="item.id" class="business-actions">
        <div class="payroll-adjustment-detail">
          <strong>{{ item.label }} · {{ item.amount }} 元</strong>
          <span>{{ item.job_label }}</span>
          <span v-if="item.original_label">原工资 {{ item.original_label }}</span>
          <span>{{ item.reason }}</span>
        </div>
        <a-tag v-if="item.status_code === 'VOID'">已作废</a-tag>
        <a-tag v-else-if="item.needs_review" color="warning">来源待复核</a-tag>
        <a-tag v-else-if="!item.current">历史版本</a-tag>
        <a-tag v-else-if="item.status_code === 'CONFIRMED'" color="success">已确认</a-tag>
        <a-popconfirm v-else title="确认这项工资调整及其来源？" ok-text="确认" cancel-text="取消" @confirm="confirmAdjustment(item.id)">
          <a-button size="small" :disabled="saving">确认调整</a-button>
        </a-popconfirm>
      </li>
    </ul>
  </section>

  <a-modal wrap-class-name="business-dialog" :open="!!action" :title="action ? labels[action] : ''" :ok-text="action ? labels[action] : ''"
    :width="(isRegularTrial && (isSegmented || form.roleGroups.length > 0)) || checkingDelta ? 720 : undefined" cancel-text="取消" :confirm-loading="saving"
    :ok-button-props="{ disabled: (isRegularTrial && (!wageContext || (form.roleGroups.length > 0 && !roleGroupPreview))) ||
      (checkingDelta && (!canRecordDelta || (!!deltaReview?.pending_id && !form.replacePending) ||
        (action === 'attendanceDelta' && !form.reason.trim()))) }"
    :mask-closable="false" @ok="save()" @cancel="!saving && (action = undefined)">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon :message="formError" />
    <a-form v-if="action" layout="vertical" :disabled="saving" @finish="save()">
      <p v-if="selected"><strong>{{ selected.employee_name }}</strong> · {{ selected.employee_no }}</p>
      <template v-if="action === 'batch'">
        <a-form-item label="批次编号" html-for="payroll-code" required><a-input id="payroll-code" v-model:value="form.batchCode" :maxlength="32" placeholder="例如 2026-11-常规" /></a-form-item>
        <a-form-item label="批次类型" html-for="payroll-kind" required>
          <a-select id="payroll-kind" v-model:value="form.batchKind" aria-label="批次类型" :get-popup-container="popup"
            :options="[{ value: 'REGULAR', label: '月度核算' }, { value: 'SUPPLEMENT', label: '独立补差' }]" />
        </a-form-item>
        <div class="business-grid">
          <a-form-item label="业务起日" html-for="payroll-start" required><a-input id="payroll-start" v-model:value="form.start" type="date" /></a-form-item>
          <a-form-item label="业务截止日（不含）" html-for="payroll-end" required><a-input id="payroll-end" v-model:value="form.end" type="date" /></a-form-item>
        </div>
      </template>
      <template v-if="action === 'reviseBatch'">
        <p>{{ batch?.label }} · {{ batch?.business_period_start }} 至 {{ batch?.business_period_end }}（不含）</p>
        <p class="muted">新版本沿用当前批次和业务期间，请重新选用已确认的工资来源。</p>
        <a-form-item label="更正原因" html-for="payroll-revise-reason" required>
          <a-textarea id="payroll-revise-reason" v-model:value="form.reason" :maxlength="2000" :rows="2" />
        </a-form-item>
      </template>
      <a-form-item v-if="action === 'prepare' || (action === 'adjustment' && !correcting)" label="员工任用" html-for="payroll-job" required>
        <a-select id="payroll-job" v-model:value="form.employment" aria-label="员工任用" :options="byOption(action === 'prepare' ? prepareJobs : context?.jobs)"
          :get-popup-container="popup" show-search option-filter-prop="label" placeholder="按姓名或工号选择" @change="chooseJob" />
      </a-form-item>
      <template v-if="action === 'prepare'">
        <a-form-item v-if="!supplement" label="确认出勤" html-for="payroll-attendance" required><a-select id="payroll-attendance" v-model:value="form.attendance"
          aria-label="确认出勤" :options="byJob(context?.attendance)" :get-popup-container="popup" :disabled="!form.employment" placeholder="选择该任用的出勤版本" /></a-form-item>
        <p v-if="wageLoading" role="status" class="muted">正在读取确认的工资标准…</p>
        <a-alert v-if="wageError" type="error" class="business-alert" role="alert" show-icon :message="wageError" />
        <section v-if="isRegularTrial && isSegmented && wageContext" aria-labelledby="payroll-segment-heading" class="payroll-segments">
          <h2 id="payroll-segment-heading">工资分段核定</h2>
          <p>确认月度出勤 {{ wageContext.required_units }} 应出勤 / {{ wageContext.credited_units }} 计薪出勤（{{ wageContext.unit }}）。
            按各段已核定的金额填报，出勤合计须与月度出勤一致。</p>
          <template v-for="(segment, index) in wageContext.segments" :key="segment.wage_standard_id + ':' + segment.valid_from">
            <fieldset v-if="segmentEntries[index]" class="payroll-segment">
              <legend>第 {{ index + 1 }} 段</legend>
              <p class="muted">{{ segment.valid_from }} 至 {{ segment.valid_to }}（不含） · {{ segment.standard_source }} V{{ segment.standard_version }}</p>
              <div class="business-grid">
                <a-form-item label="本段应出勤" :html-for="`wage-required-${index}`" required>
                  <a-input :id="`wage-required-${index}`" v-model:value="segmentEntries[index]!.required_units" inputmode="decimal" :suffix="wageContext.unit" />
                </a-form-item>
                <a-form-item label="本段计薪出勤" :html-for="`wage-credited-${index}`" required>
                  <a-input :id="`wage-credited-${index}`" v-model:value="segmentEntries[index]!.credited_units" inputmode="decimal" :suffix="wageContext.unit" />
                </a-form-item>
                <a-form-item v-if="segment.standard_prorated_base !== null" label="本段折算基数" :html-for="`wage-base-${index}`"
                  :extra="`版本月标准 ¥${segment.standard_prorated_base}`" required>
                  <a-input :id="`wage-base-${index}`" v-model:value="segmentEntries[index]!.prorated_base" inputmode="decimal" suffix="元" />
                </a-form-item>
                <a-form-item v-if="segment.standard_fixed_amount !== null" label="本段固定金额" :html-for="`wage-fixed-${index}`"
                  :extra="`版本月标准 ¥${segment.standard_fixed_amount}`" required>
                  <a-input :id="`wage-fixed-${index}`" v-model:value="segmentEntries[index]!.fixed_amount" inputmode="decimal" suffix="元" />
                </a-form-item>
              </div>
              <a-form-item label="本段核定依据" :html-for="`wage-reference-${index}`" required>
                <a-input :id="`wage-reference-${index}`" v-model:value="segmentEntries[index]!.source_reference" :maxlength="255" placeholder="填写核定单号或依据" />
              </a-form-item>
            </fieldset>
          </template>
        </section>
        <fieldset v-if="isRegularTrial && groupedPerformance.size" class="payroll-segment">
          <legend>方案角色组</legend>
          <a-form-item label="计入角色组" html-for="payroll-role-groups" extra="按已确认方案核对各角色结果和采用金额。">
            <a-select id="payroll-role-groups" v-model:value="form.roleGroups" aria-label="计入角色组" mode="multiple" show-arrow
              show-search option-filter-prop="label" :options="[...groupedPerformance.values()]" :get-popup-container="popup" />
          </a-form-item>
          <template v-if="form.roleGroups.length">
            <a-form-item label="角色组核对依据" html-for="payroll-role-group-basis" required>
              <a-input id="payroll-role-group-basis" v-model:value="form.roleGroupBasis" :maxlength="2000" />
            </a-form-item>
            <a-button :loading="roleGroupLoading" :disabled="!roleGroupRequest" @click="previewRoleGroups">核对角色组结果</a-button>
            <a-alert v-if="roleGroupError" type="error" class="business-alert" show-icon role="alert" :message="roleGroupError" />
            <RoleMergeReview v-if="roleGroupPreview" :groups="roleGroupPreview.items" />
          </template>
        </fieldset>
        <a-form-item v-if="!supplement" label="计入绩效" html-for="payroll-performance" extra="选择单独采用的绩效结果，多个结果填写汇总依据。">
          <a-select id="payroll-performance" v-model:value="form.performance" aria-label="计入绩效" mode="multiple" show-arrow
            :options="byJob(context?.performance.filter(item => !item.role_merge_policy))" :get-popup-container="popup" show-search
            option-filter-prop="label" placeholder="选择已确认绩效" /></a-form-item>
        <a-form-item label="计入调整" html-for="payroll-adjustments" :required="supplement"><a-select id="payroll-adjustments" v-model:value="form.adjustments"
          aria-label="计入调整" mode="multiple" show-arrow :options="byJob(adjustmentOptions)"
          :get-popup-container="popup" show-search option-filter-prop="label" placeholder="选择已确认调整" /></a-form-item>
        <a-form-item v-if="!supplement" label="绩效汇总依据" html-for="payroll-basis"><a-input id="payroll-basis" v-model:value="form.basis" :maxlength="2000" /></a-form-item>
      </template>
      <template v-if="action === 'adjustment'">
        <a-form-item v-if="!correcting" label="来源类型" html-for="payroll-adjustment-kind" required>
          <a-select id="payroll-adjustment-kind" v-model:value="form.adjustmentKind" aria-label="来源类型" :get-popup-container="popup"
            :options="[{ value: 'MANUAL', label: '手工依据' }, { value: 'SPECIAL', label: '已确认专项事实' }, { value: 'VIOLATION', label: '已确认项目违规责任' }]"
            @change="chooseAdjustmentKind" />
        </a-form-item>
        <a-form-item label="调整类别" html-for="payroll-category"><a-select id="payroll-category" v-model:value="form.category" aria-label="调整类别"
          :options="['REWARD', 'PENALTY', 'BUSINESS', 'CORRECTION'].map(value => ({ value, label: codes[value] }))"
          :disabled="form.adjustmentKind === 'VIOLATION'" :get-popup-container="popup" /></a-form-item>
        <template v-if="linkedAdjustment">
          <a-form-item label="已确认调整依据" html-for="payroll-adjustment-origin" :help="adjustmentSourceError || undefined"
            :validate-status="adjustmentSourceError ? 'error' : undefined" required>
            <a-select id="payroll-adjustment-origin" v-model:value="form.adjustmentSource" aria-label="已确认调整依据"
              :options="byOption(adjustmentSources)" :get-popup-container="popup" show-search option-filter-prop="label"
              :loading="adjustmentSourceLoading" :disabled="!form.employment || adjustmentSourceLoading"
              :placeholder="form.employment ? '选择一条已确认来源' : '先选择员工任用'" not-found-content="此任用暂无可选的确认依据" />
          </a-form-item>
          <p v-if="selectedAdjustmentSource" class="muted">
            事实日期 {{ selectedAdjustmentSource.date }}，入账月 {{ appliedMonth }}。
            <template v-if="selectedAdjustmentSource.suggested_amount !== null">来源建议金额 {{ selectedAdjustmentSource.suggested_amount }} 元。</template>
          </p>
          <a-form-item v-if="selectedAdjustmentSource?.previous_id">
            <a-checkbox v-model:checked="form.replaceAdjustment">以本次核定更正原未计薪调整</a-checkbox>
          </a-form-item>
        </template>
        <template v-if="correcting">
          <p>补差入账月 {{ appliedMonth }}</p>
          <a-form-item label="原工资月份" html-for="payroll-original-month" required>
            <a-input id="payroll-original-month" v-model:value="form.originalMonth" type="month" :max="appliedMonth" />
          </a-form-item>
          <a-form-item label="已确认原工资" html-for="payroll-original" :help="historyError || undefined" :validate-status="historyError ? 'error' : undefined" required>
            <a-select id="payroll-original" v-model:value="form.originalPayroll" aria-label="已确认原工资"
              :options="byOption(originalPayrolls)" :loading="historyLoading" :disabled="!form.originalMonth || historyLoading"
              :get-popup-container="popup" show-search option-filter-prop="label" placeholder="按姓名、工号或批次选择" />
          </a-form-item>
        </template>
        <a-form-item label="调整金额" html-for="payroll-adjustment" extra="增加填正数，扣除填负数。" required><a-input id="payroll-adjustment" v-model:value="form.amount" inputmode="decimal" suffix="元" /></a-form-item>
        <a-form-item label="调整依据" html-for="payroll-adjustment-note" required><a-textarea id="payroll-adjustment-note" v-model:value="form.reason" :rows="2" /></a-form-item>
      </template>
      <template v-if="checkingDelta">
        <p v-if="action !== 'attendanceDelta'">补差入账月 {{ appliedMonth }}</p>
        <div class="business-grid">
          <a-form-item label="原工资月份" html-for="payroll-delta-month" required>
            <a-input id="payroll-delta-month" v-model:value="form.originalMonth" type="month"
              :max="action === 'attendanceDelta' ? undefined : appliedMonth" />
          </a-form-item>
          <a-form-item v-if="action === 'attendanceDelta' && !attendanceDelta?.can_void_pending" label="补差入账月" html-for="payroll-attendance-posting-month"
            :extra="deltaMinimumMonth ? `可选择 ${deltaMinimumMonth} 或之后的月份。` : '请选择本次补差要登记的月份。'" required>
            <a-input id="payroll-attendance-posting-month" v-model:value="form.deltaPostingMonth" type="month" :min="deltaMinimumMonth" />
          </a-form-item>
          <a-form-item :label="deltaOriginalLabel" html-for="payroll-delta-line" :class="{ 'payroll-delta-wide': action === 'attendanceDelta' }" required>
            <a-select id="payroll-delta-line" v-model:value="form.deltaLine" :aria-label="deltaOriginalLabel"
              :options="byOption(deltaLines)" :get-popup-container="popup" :loading="deltaLoading" show-search
              option-filter-prop="label"
              :placeholder="action === 'attendanceDelta' ? '选择已封账且有新版确认出勤的工资明细' :
                action === 'roleGroupDelta' ? '选择已确认工资的互斥角色组' : '选择已有新版确认绩效的原工资明细'"
              :not-found-content="action === 'attendanceDelta' ? '此原工资月暂无可核对的出勤更正' :
                action === 'roleGroupDelta' ? '此原工资月暂无可核对的角色组' : '此原工资月暂无可核对的新版绩效'" />
          </a-form-item>
        </div>
        <a-alert v-if="deltaError" type="error" show-icon :message="deltaError" />
        <a-button v-if="form.deltaLine && deltaError" :loading="deltaLoading" @click="deltaRead += 1">重新读取差额</a-button>
        <a-button v-else-if="action === 'attendanceDelta' && form.originalMonth && deltaError" :loading="deltaLoading"
          @click="deltaListRead += 1">重新读取出勤明细</a-button>
        <template v-if="deltaReview">
          <section v-if="attendanceDelta" aria-label="出勤补差金额">
            <p class="muted">原封账工资 #{{ attendanceDelta.original_payroll_id }} · 出勤明细 #{{ attendanceDelta.original_line_id }}</p>
            <dl class="payroll-detail payroll-delta-amounts">
              <div>
                <dt>原工资采用的出勤 V{{ attendanceDelta.original_attendance_revision }}</dt>
                <dd>{{ attendanceDelta.original_amount }} 元 <span class="muted">· 出勤 #{{ attendanceDelta.original_attendance_id }}</span></dd>
              </div>
              <div><dt>已入账基线</dt><dd>{{ attendanceDelta.baseline_amount }} 元</dd></div>
              <div>
                <dt>当前确认出勤 V{{ attendanceDelta.revised_attendance_revision }}</dt>
                <dd>{{ attendanceDelta.revised_amount }} 元 <span class="muted">· 出勤 #{{ attendanceDelta.revised_attendance_id }}</span></dd>
              </div>
              <div><dt>本次待审核差额</dt><dd><strong>{{ signedAmount(attendanceDelta.delta_amount) }} 元</strong></dd></div>
            </dl>
          </section>
          <template v-else-if="roleGroupDelta">
            <dl class="payroll-detail payroll-delta-amounts" aria-label="角色组差额金额">
              <div><dt>原入薪</dt><dd>¥{{ roleGroupDelta.original_amount }}</dd></div>
              <div><dt>已入账基线</dt><dd>¥{{ roleGroupDelta.baseline_amount }}</dd></div>
              <div><dt>当前采用</dt><dd>¥{{ roleGroupDelta.revised_amount }}</dd></div>
              <div><dt>本次待审核差额</dt><dd><strong>¥{{ roleGroupDelta.delta_amount }}</strong></dd></div>
            </dl>
            <div class="business-grid payroll-delta-groups">
              <div><h3>原工资采用</h3><RoleMergeReview :groups="[roleGroupDelta.original]" label="原工资角色组" /></div>
              <div><h3>当前绩效采用</h3><RoleMergeReview :groups="[roleGroupDelta.current]" label="当前绩效角色组" /></div>
            </div>
          </template>
          <template v-else-if="itemDelta">
            <p class="muted">原业绩期间 {{ itemDelta.business_period_start }} 至 {{ itemDelta.business_period_end }}（不含）</p>
            <dl class="payroll-detail">
              <dt>原工资采用的绩效 V{{ itemDelta.original_revision }}（输入 #{{ itemDelta.original_input_id }}）</dt>
              <dd>¥{{ itemDelta.original_amount }}</dd>
              <dt>已入账基线</dt><dd>¥{{ itemDelta.baseline_amount }}</dd>
              <dt>已确认绩效 V{{ itemDelta.revised_revision }}（输入 #{{ itemDelta.revised_input_id }}）</dt>
              <dd>¥{{ itemDelta.revised_amount }}</dd>
              <dt>本次待审核差额</dt><dd>¥{{ itemDelta.delta }}</dd>
            </dl>
          </template>
          <a-alert v-if="deltaReview.waiting_for_payroll" type="info" message="前一补差已确认应发，请先完成该批次实发及封账。" />
          <a-alert v-else-if="deltaReview.pending_is_current" type="info"
            :message="attendanceDelta?.pending_period_month ?
              `本版已登记，可在 ${attendanceDelta.pending_period_month.slice(0, 7)} 的调整列表复核。` :
              attendanceDelta ? '本版已登记，可在入账月的调整列表复核。' : '本版已登记，可在所选入账月的调整列表复核。'" />
          <a-alert v-else-if="deltaMonthTooEarly && !attendanceDelta?.can_void_pending" type="warning"
            :message="`请选择 ${deltaMinimumMonth} 或之后的补差入账月。`" />
          <a-alert v-else-if="attendanceDelta?.manual_corrections" type="warning"
            :message="`原工资已有 ${attendanceDelta.manual_corrections} 条人工补差，请先核对是否涉及本次出勤。`" />
          <a-alert v-else-if="attendanceDelta?.delta_amount.startsWith('-')" type="warning" message="本次为负差，待财务核对。" />
          <a-alert v-else-if="!deltaServiceAllowsSubmit" type="info"
            :message="attendanceDelta ? '本次无可登记的补差金额。' : '本次无待补差额。'" />
          <template v-else>
            <a-alert v-if="deltaReview.manual_corrections" type="warning" class="business-alert"
              :message="`原工资已有 ${deltaReview.manual_corrections} 条人工补差，请核对是否涉及同一绩效事项。`" />
            <a-form-item v-if="deltaReview.pending_id">
              <a-checkbox v-model:checked="form.replacePending">以新版差额替代原未入账调整</a-checkbox>
              <p v-if="attendanceDelta?.pending_period_month" class="muted">原调整入账月 {{ attendanceDelta.pending_period_month.slice(0, 7) }}。</p>
            </a-form-item>
            <a-form-item label="补差核对说明" html-for="payroll-delta-reason" required>
              <a-textarea id="payroll-delta-reason" v-model:value="form.reason" :maxlength="2000" :rows="2" />
            </a-form-item>
          </template>
          <section v-if="attendanceDelta?.can_void_pending && attendanceDelta.pending_period_month" class="payroll-attendance-void"
            aria-label="作废原未入账补差">
            <p>原未入账补差 #{{ attendanceDelta.pending_id }} · 入账月 {{ attendanceDelta.pending_period_month.slice(0, 7) }}</p>
            <a-form-item label="作废原因" html-for="payroll-attendance-void-reason" required>
              <a-textarea id="payroll-attendance-void-reason" v-model:value="form.reason" :maxlength="2000" :rows="2" />
            </a-form-item>
            <a-popconfirm title="确认作废原未入账出勤补差？" ok-text="确认作废" cancel-text="返回"
              :disabled="!form.reason.trim() || saving" @confirm="save(true)">
              <a-button danger :disabled="!form.reason.trim() || saving">作废原未入账补差</a-button>
            </a-popconfirm>
          </section>
        </template>
      </template>
      <p v-if="action === 'gross'">确认后固定本版应发金额 ¥{{ selected?.gross_amount }} 及其来源，可在详情查看财务交接指纹。</p>
      <template v-if="action === 'tax'">
        <p>回填关联已确认应发 ¥{{ selected?.gross_amount }}。财务确认税额为零时填写 0。</p>
        <a-form-item label="确认税额" html-for="payroll-tax" required><a-input id="payroll-tax" v-model:value="form.tax" inputmode="decimal" suffix="元" /></a-form-item>
        <a-form-item v-if="selected?.latest_tax_id" label="回填更正原因" html-for="payroll-tax-reason" required><a-input id="payroll-tax-reason" v-model:value="form.correction" /></a-form-item>
      </template>
      <template v-if="action === 'net'">
        <a-form-item label="确认社保" html-for="payroll-social" required><a-select id="payroll-social" v-model:value="form.social" aria-label="确认社保"
          :options="byOption(context?.socials.filter(item => item.employee_id === selected?.employee_id))" :get-popup-container="popup" placeholder="选择确认的社保版本" /></a-form-item>
        <a-form-item label="本任用个人社保" html-for="payroll-share" :required="supplement"
          :extra="supplement ? '填写本次补差已确认的社保分额，确认为零时填写 0。' : '同月有多次任用时填写已核定分额。'"><a-input id="payroll-share" v-model:value="form.amount" inputmode="decimal" suffix="元" /></a-form-item>
        <a-form-item :label="supplement ? '补差社保依据' : '多任用分配依据'" html-for="payroll-social-basis" :required="supplement"><a-input id="payroll-social-basis" v-model:value="form.basis" /></a-form-item>
      </template>
      <template v-if="action === 'payment'">
        <a-form-item label="实际付款状态" html-for="payroll-payment-status"><a-select id="payroll-payment-status" v-model:value="form.payment" aria-label="实际付款状态"
          :options="[{ value: 'PAID', label: '已付款' }, { value: 'RECEIVED', label: '已接收' }, { value: 'SUBMITTED', label: '已提交' }, { value: 'FAILED', label: '付款失败' }]" :get-popup-container="popup" /></a-form-item>
        <a-form-item label="回执时刻（北京时间）" html-for="payroll-paid-at" required><a-input id="payroll-paid-at" v-model:value="form.occurredAt" type="datetime-local" /></a-form-item>
        <a-form-item v-if="form.payment === 'PAID'" label="实付金额" html-for="payroll-paid-amount" required><a-input id="payroll-paid-amount" v-model:value="form.amount" inputmode="decimal" suffix="元" /></a-form-item>
      </template>
      <div v-if="['tax', 'payment', 'adjustment'].includes(action) && !linkedAdjustment" class="business-grid">
        <a-form-item label="来源记录编号" html-for="payroll-source" required><a-input id="payroll-source" v-model:value="form.source" /></a-form-item>
        <a-form-item label="来源版本" html-for="payroll-source-version" required><a-input id="payroll-source-version" v-model:value="form.version" /></a-form-item>
      </div>
      <p v-if="action === 'close'">确认批次内全部实发结果后封账。后续更正使用新版本或独立补差批次。</p>
    </a-form>
  </a-modal>

  <a-modal wrap-class-name="business-dialog" :open="!!details" title="工资依据与财务交接" :footer="null" @cancel="details = undefined">
    <template v-if="details && detailRow">
      <p>{{ detailRow.employee_name }} · {{ detailRow.employee_no ?? '任用待匹配' }}</p>
      <dl class="payroll-detail"><dt>应发</dt><dd>{{ detailRow.gross_amount ?? '待试算' }}</dd><dt>实发</dt><dd>{{ detailRow.net_amount ?? '待确认' }}</dd></dl>
      <ul class="business-list"><li v-for="(line, index) in details.lines" :key="index">
        {{ codes[line.code] ?? line.code }} · {{ line.amount }} 元
        <span v-if="line.source.original_payroll_record_id"> · 原工资 {{ line.source.original_period_month?.slice(0, 7) }} · #{{ line.source.original_payroll_record_id }}</span>
        <span v-if="line.source.original_performance_line_id"> · 原绩效明细 #{{ line.source.original_performance_line_id }} · 新绩效 #{{ line.source.revised_performance_item_id }}</span>
        <span v-if="line.source.original_attendance_line_id"> · 原出勤明细 #{{ line.source.original_attendance_line_id }} · 新出勤 #{{ line.source.revised_attendance_id }} V{{ line.source.revised_attendance_revision }}</span>
        <span v-if="line.source.special_event_id"> · 专项事实 #{{ line.source.special_event_id }} V{{ line.source.special_event_revision }}</span>
        <span v-if="line.source.violation_party_id"> · 违规事实 #{{ line.source.violation_id }} V{{ line.source.violation_revision }} · 责任 #{{ line.source.violation_party_id }} V{{ line.source.violation_party_revision }}</span>
        <div v-if="line.calculation" class="muted">
          {{ line.source.from }} 至 {{ line.source.to }}（不含） · 工资标准 #{{ line.wage_standard_id }}<br>
          应出勤 {{ line.calculation.required_units }} · 计薪出勤 {{ line.calculation.credited_units }} {{ line.calculation.unit ?? '' }}<br>
          折算基数 ¥{{ line.calculation.standard_amount }} · 固定金额 ¥{{ line.calculation.fixed_amount }}
          <template v-if="line.calculation.allocation_reference"><br>核定依据 {{ line.calculation.allocation_reference }}</template>
        </div>
      </li></ul>
      <RoleMergeReview :groups="details.performance_role_groups ?? []" />
      <section v-for="correction in details.role_group_corrections ?? []" :key="correction.adjustment_id" aria-label="已入薪角色组补差">
        <h3>互斥角色组补差 · {{ correction.delta_amount }} 元</h3>
        <p>原工资采用 ¥{{ correction.original_amount }}，已入账基线 ¥{{ correction.baseline_amount }}，当前采用 ¥{{ correction.revised_amount }}。</p>
        <RoleMergeReview :groups="[correction.original]" label="补差原角色组" />
        <RoleMergeReview :groups="[correction.current]" label="补差采用角色组" />
      </section>
      <section v-for="correction in details.attendance_corrections ?? []" :key="correction.adjustment_id" aria-label="已入薪出勤补差">
        <h3>出勤更正补差 · {{ signedAmount(correction.amount) }} 元</h3>
        <dl class="payroll-detail payroll-delta-amounts">
          <div>
            <dt>原工资采用的出勤 V{{ correction.original_attendance_revision }}</dt>
            <dd>{{ correction.original_amount }} 元 · 出勤 #{{ correction.original_attendance_id }}</dd>
          </div>
          <div><dt>已入账基线</dt><dd>{{ correction.baseline_amount }} 元 · 出勤 #{{ correction.baseline_attendance_id }}</dd></div>
          <div>
            <dt>入账时采用的出勤 V{{ correction.revised_attendance_revision }}</dt>
            <dd>{{ correction.revised_amount }} 元 · 出勤 #{{ correction.revised_attendance_id }}</dd>
          </div>
        </dl>
        <p class="muted">
          原工资明细 #{{ correction.original_line_id }} · 工资标准 #{{ correction.wage_standard_id }}<br>
          业务期间 {{ correction.business_period_start }} 至 {{ correction.business_period_end }}（不含）<br>
          应出勤 {{ correction.required_units }} · 计薪出勤 {{ correction.credited_units }}
          {{ attendanceUnitLabels[correction.unit_code] ?? correction.unit_code }}<br>
          折算基数 {{ correction.prorated_base }} 元 · 固定金额 {{ correction.fixed_amount }} 元
        </p>
      </section>
      <dl v-if="details.handoff" class="payroll-detail"><dt>应发版本指纹</dt><dd>{{ details.handoff.gross_fingerprint }}</dd></dl>
    </template>
  </a-modal>
</template>

<style scoped>
.payroll-actions { margin-bottom: 12px; }
.payroll-detail { margin: 12px 0; }
.payroll-detail dt { color: var(--muted); font-weight: 550; }
.payroll-detail dd { margin: 0 0 8px; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.payroll-delta-amounts { display: grid; grid-template-columns: repeat(auto-fit, minmax(125px, 1fr)); gap: 8px 16px; }
.payroll-delta-wide { grid-column: 1 / -1; }
.payroll-attendance-void { margin-top: 12px; padding: 12px; border: 1px solid var(--line); border-radius: var(--radius); }
.payroll-delta-groups { margin-bottom: 16px; }
.payroll-delta-groups > div { min-width: 0; }
.payroll-delta-groups h3 { font-size: 14px; margin: 0 0 4px; }
.payroll-adjustment-detail { display: grid; gap: 4px; overflow-wrap: anywhere; }
.payroll-segments h2 { font-size: 16px; margin: 0 0 8px; }
.payroll-segment { min-width: 0; margin-bottom: 12px; padding: 8px 12px 0; border: 1px solid var(--line); border-radius: 8px; }
.payroll-segment legend { float: none; width: auto; padding: 0 5px; font-size: 14px; }
</style>
