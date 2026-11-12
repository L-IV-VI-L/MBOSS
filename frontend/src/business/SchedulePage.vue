<script setup lang="ts">
/** 排班工作区统一处理计划、审核、发布快照和通知事实。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import ScheduleStaffingIssues, { type StaffingIssue, type StaffingParticipant } from './ScheduleStaffingIssues.vue'
import './records.css'

interface Option { id: number; name: string }
interface Room extends Option { valid_from: string; valid_to: string | null }
interface Member extends Option {
  room_id: number; employee_id: number; role_code: string; role_name: string; valid_from: string; valid_to: string | null
}
interface Template {
  id: number; project_room_id: number; shift_code: string; start_time: string; end_time: string;
  end_day_offset: number; valid_from: string; valid_to: string | null
}
interface ShiftPerson { member_id: number | null; employee_name: string; role_name: string; performance_share: string | null }
interface StaffingReview {
  status_code: 'CLEAR' | 'REVIEW_REQUIRED' | 'BLOCKED'
  fingerprint: string | null
  issues: StaffingIssue[]
  participants: StaffingParticipant[]
}
interface PublishedStaffingReview {
  mode: 'INITIAL' | 'SHIFT_CHANGE' | 'RECONFIRMED'; reviewed_at: string; reason: string | null; participants: StaffingParticipant[]
}
interface StaffingValidation { staffing_validation: true; staffing_message: string; staffing_review?: StaffingReview | null }
interface Shift {
  id: number; room_id: number; room_name: string; business_date: string; shift_code: string;
  start: string; end: string; status_code: string; was_published: boolean; revision_no: number; participants: ShiftPerson[]
  staffing_review?: StaffingReview
}
interface Change { id: number; shift_id: number; reason: string; revision_no: number }
interface ReleaseVersion {
  id: number; release_code: string; revision_no: number; published_at: string
  date_from: string; date_to: string; publish_note: string | null; is_current: boolean
}
interface PublishedShift {
  id: number; revision_no: number; room_name: string; business_date: string; shift_code: string
  start_at: string; end_at: string; status_code: string; people: { name: string; role_name: string }[]
  staffing_review?: PublishedStaffingReview | null
}
type NotificationStatus = 'PENDING' | 'SENT' | 'FAILED' | 'SUPERSEDED'
interface NotificationRow {
  id: number; release_id: number; trigger_code: string; channel_code: string; recipient_key: string
  scheduled_at: string; sent_at: string | null; attempt_count: number; status_code: NotificationStatus
  external_message_key: string | null; last_error: string | null
}
interface ReleaseDetails { items: NotificationRow[]; published_shifts: PublishedShift[] }
interface Schedule {
  items: Shift[]; rooms: Room[]; members: Member[]; templates: Template[]; pending_changes: Change[];
  release: { id: number; release_code: string; revision_no: number; published_at: string } | null
  release_history: ReleaseVersion[]
}
type Editor = 'create' | 'change' | 'cancel' | 'member' | 'template' | 'release' | 'review'
interface PersonDraft { memberId?: number; share: string }

const projects = ref<Option[]>([])
const employees = ref<Option[]>([])
const projectId = ref<number>()
const dates = reactive({ start: '', end: '' })
const applied = ref<{ projectId: number; start: string; end: string }>()
const schedule = ref<Schedule>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const formStaffing = ref<StaffingReview>()
const changeStaffingAdopted = ref(false)
const changeStaffingReason = ref('')
const notice = ref('')
const editor = ref<Editor>()
const selected = ref<Shift>()
const selectedChange = ref<Change>()
const shift = reactive({
  roomId: undefined as number | undefined, templateId: undefined as number | undefined, code: 'A',
  businessDate: '', start: '', end: '', people: [] as PersonDraft[],
})
const member = reactive({ roomId: undefined as number | undefined, employeeId: undefined as number | undefined,
  role: 'HOST', from: '', to: '' })
const template = reactive({ roomId: undefined as number | undefined, code: 'A', start: '', end: '', from: '', to: '', overnight: false })
const note = ref('')
const approve = ref('APPROVE')
const releaseId = ref<number>()
const releaseDetails = ref<ReleaseDetails>()
const releaseLoading = ref(false)
const releaseError = ref('')
const releaseShiftIds = ref<number[]>([])
const releaseStaffing = reactive<Record<number, { fingerprint?: string; reason: string }>>({})
const releaseNeedsReload = ref(false)
const staffingSavingId = ref<number>()
const reviewedShiftIds = ref<number[]>([])
const notificationEditor = ref<'intent' | 'receipt'>()
const notificationTarget = ref<NotificationRow>()
const notificationSaving = ref(false)
const notificationError = ref('')
const notificationDraft = reactive({
  trigger: undefined as string | undefined, channel: '', recipient: '', scheduledAt: '',
  status: undefined as Exclude<NotificationStatus, 'PENDING'> | undefined, sentAt: '', externalKey: '', lastError: '',
})
let loadId = 0
let writeKey = ''
let releaseLoadId = 0

const codes = ['A', 'B', 'C', 'D', 'E'].map(value => ({ value, label: `${value} 班` }))
const roles = [
  { value: 'HOST', label: '主播' }, { value: 'CONTROL', label: '场控' },
  { value: 'OPERATOR', label: '运营' }, { value: 'CONTENT', label: '内容' }, { value: 'PM', label: '项目管理' },
]
const labels: Record<Editor, string> = {
  create: '新建班次', change: '编辑班次', cancel: '申请取消班次', member: '添加直播间人员',
  template: '新建班次模板', release: '发布排班', review: '审核调班',
}
const actionText: Record<Editor, string> = {
  create: '保存班次', change: '保存修改', cancel: '提交取消', member: '保存房间人员',
  template: '保存模板', release: '确认发布', review: '提交审核结果',
}
const statuses: Record<string, string> = { DRAFT: '草稿', PUBLISHED: '已发布', CANCELLED: '已取消' }
const triggers = [
  { value: 'QUIET_60_MIN', label: '静默 60 分钟' }, { value: 'NEXT_DAY_1700', label: '17:00 次日排班' },
]
const notificationStatuses = {
  PENDING: { label: '待发送', color: 'default' }, FAILED: { label: '发送失败', color: 'error' },
  SENT: { label: '已发送', color: 'success' }, SUPERSEDED: { label: '已替代', color: 'default' },
}
const receiptOptions = (['FAILED', 'SENT', 'SUPERSEDED'] as const).map(value => ({ value, label: notificationStatuses[value].label }))
const notificationColumns = [
  { title: '触发与接收对象', key: 'recipient', width: 188 }, { title: '计划通知时刻', key: 'planned', width: 162 },
  { title: '最近回执', key: 'status', width: 122 }, { title: '结果与来源', key: 'evidence', width: 240 },
  { title: '操作', key: 'action', width: 112 },
]
const columns = [
  { title: '业务日 / 班次', key: 'date', width: 138 }, { title: '直播间', dataIndex: 'room_name', width: 136 },
  { title: '计划时段（北京时间）', key: 'times', width: 190 }, { title: '计划人员', key: 'people', width: 220 },
  { title: '状态', key: 'status', width: 100 }, { title: '操作', key: 'actions', width: 135 },
]
const options = (items: Option[] = []) => items.map(item => ({ value: item.id, label: item.name }))
const eligibleMembers = computed(() => (schedule.value?.members ?? []).filter(item => item.room_id === shift.roomId
  && item.valid_from <= shift.businessDate && (!item.valid_to || shift.businessDate < item.valid_to)))
const eligibleTemplates = computed(() => (schedule.value?.templates ?? []).filter(item => item.project_room_id === shift.roomId
  && item.valid_from <= shift.businessDate && (!item.valid_to || shift.businessDate < item.valid_to)))
const publishable = computed(() => (schedule.value?.items ?? []).filter(item => item.status_code !== 'CANCELLED' || item.was_published))
const selectedReleaseShifts = computed(() => publishable.value.filter(item => releaseShiftIds.value.includes(item.id)))
const needsStaffingReview = (item: Shift) => item.staffing_review?.status_code === 'REVIEW_REQUIRED'
const staffingBlocks = (item: Shift) => item.staffing_review?.status_code === 'BLOCKED'
const scopeMatches = computed(() => !!applied.value && applied.value.projectId === projectId.value
  && applied.value.start === dates.start && applied.value.end === dates.end)
const releaseReady = computed(() => scopeMatches.value && !loading.value && !staffingSavingId.value && !releaseNeedsReload.value
  && selectedReleaseShifts.value.length > 0
  && selectedReleaseShifts.value.every(item => !staffingBlocks(item) && !needsStaffingReview(item)))
const changeStaffingCandidate = computed(() => editor.value === 'change' && formStaffing.value?.status_code === 'REVIEW_REQUIRED'
  ? formStaffing.value : undefined)
const changeStaffingReady = computed(() => !changeStaffingCandidate.value
  || (!!changeStaffingCandidate.value.fingerprint && changeStaffingAdopted.value && !!changeStaffingReason.value.trim()))
const selectedRelease = computed(() => schedule.value?.release_history.find(item => item.id === releaseId.value))
const receiptAttempt = computed(() => {
  if (!notificationTarget.value || !notificationDraft.status) return undefined
  return notificationTarget.value.attempt_count + (notificationDraft.status === 'SUPERSEDED' ? 0 : 1)
})
const displayedTimes = (text: string) => text.slice(0, 16).replace('T', ' ')
const shiftLabel = (item: Shift) => `${item.business_date} · ${item.shift_code} 班 · ${item.room_name}`
const localClock = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Shanghai' })
const releaseTime = (text: string) => localClock.format(new Date(text))
const popupContainer = (trigger: HTMLElement) => trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
const releaseOptions = computed(() => schedule.value?.release_history.map(item => ({
  value: item.id,
  label: `V${item.revision_no} · ${item.is_current ? '当前' : '历史'} · ${item.date_from} 至 ${item.date_to} · ${releaseTime(item.published_at)}`,
})))

watch(() => JSON.stringify([shift.roomId, shift.templateId, shift.code, shift.businessDate, shift.start, shift.end, shift.people]), () => {
  if ((editor.value === 'change' || editor.value === 'create') && formStaffing.value) {
    formStaffing.value = undefined
    changeStaffingAdopted.value = false
    formError.value = ''
  }
})

async function reload(preserveSchedule = false) {
  if (!projectId.value || !dates.start || !dates.end) return false
  const requestId = ++loadId
  const selection = { projectId: projectId.value, start: dates.start, end: dates.end }
  loading.value = true
  error.value = ''
  if (!preserveSchedule) schedule.value = undefined
  try {
    const parameters = new URLSearchParams({ project_id: String(selection.projectId), date_from: selection.start, date_to: selection.end })
    const result = await request<Schedule>(`/api/preview/shifts/?${parameters}`)
    if (requestId === loadId) {
      const previous = applied.value?.projectId === selection.projectId ? releaseId.value : undefined
      schedule.value = result
      applied.value = selection
      releaseId.value = result.release_history.some(item => item.id === previous)
        ? previous : result.release?.id ?? result.release_history[0]?.id
      void loadRelease()
      return true
    }
  } catch (failure) {
    if (requestId === loadId) error.value = '请选择不超过连续 7 天的业务日期范围。' + errorMessage(failure)
  } finally {
    if (requestId === loadId) loading.value = false
  }
  return false
}

onMounted(async () => {
  try {
    const [projectList, master] = await Promise.all([
      request<{ items: Option[] }>('/api/preview/projects/'),
      request<{ today: string; employees: Option[] }>('/api/preview/options/'),
    ])
    projects.value = projectList.items
    employees.value = master.employees
    projectId.value = projectList.items[0]?.id
    dates.start = master.today
    dates.end = master.today
    await reload()
  } catch (failure) { error.value = errorMessage(failure) }
})

async function loadRelease() {
  const requestId = ++releaseLoadId
  const scope = applied.value
  const release = selectedRelease.value
  releaseDetails.value = undefined
  releaseError.value = ''
  releaseLoading.value = false
  if (!scope || !release || !scopeMatches.value) return
  releaseLoading.value = true
  try {
    const data = await request<ReleaseDetails>(`/api/preview/schedule-releases/${release.id}/notifications/?project_id=${scope.projectId}`)
    if (requestId === releaseLoadId) releaseDetails.value = data
  } catch (failure) {
    if (requestId === releaseLoadId) releaseError.value = errorMessage(failure)
  } finally { if (requestId === releaseLoadId) releaseLoading.value = false }
}

function openNotification(mode: 'intent' | 'receipt', row?: NotificationRow) {
  if (!selectedRelease.value || !scopeMatches.value) return
  notificationTarget.value = row
  Object.assign(notificationDraft, {
    trigger: undefined, channel: '', recipient: '', scheduledAt: '',
    status: undefined, sentAt: '', externalKey: '', lastError: '',
  })
  notificationError.value = ''
  notice.value = ''
  notificationEditor.value = mode
}

async function saveNotification() {
  const scope = applied.value
  const release = selectedRelease.value
  if (!scope || !release || !scopeMatches.value || !notificationEditor.value || notificationSaving.value) return
  notificationError.value = ''
  notificationSaving.value = true
  const draft = notificationDraft
  try {
    if (notificationEditor.value === 'intent') {
      if (!draft.trigger || !draft.channel.trim() || !draft.recipient.trim() || !draft.scheduledAt) {
        throw new Error('请选择触发类型，并填写渠道、接收对象标识和计划通知时刻。')
      }
      await request(`/api/preview/schedule-releases/${release.id}/notifications/?project_id=${scope.projectId}`, 'POST', {
        trigger_code: draft.trigger, channel_code: draft.channel.trim(), recipient_key: draft.recipient.trim(), scheduled_at: draft.scheduledAt,
      })
      notice.value = '通知已登记。'
    } else {
      const row = notificationTarget.value
      if (!row || !draft.status || receiptAttempt.value === undefined) throw new Error('请选择实际回执状态。')
      if (draft.status === 'SENT' && !draft.sentAt) throw new Error('请填写实际发送时刻。')
      if (draft.status === 'FAILED' && !draft.lastError.trim()) throw new Error('请填写失败的错误摘要。')
      await request(`/api/preview/schedule-notifications/${row.id}/receipt/?project_id=${scope.projectId}`, 'POST', {
        attempt_no: receiptAttempt.value, status_code: draft.status,
        sent_at: draft.status === 'SENT' ? draft.sentAt : undefined,
        external_message_key: draft.status === 'SENT' ? draft.externalKey.trim() || undefined : undefined,
        last_error: draft.status === 'FAILED' ? draft.lastError.trim() : undefined,
      })
      notice.value = '实际回执已登记。'
    }
    notificationEditor.value = undefined
    await loadRelease()
  } catch (failure) {
    notificationError.value = failure instanceof Error && failure.constructor === Error ? failure.message : errorMessage(failure)
  } finally { notificationSaving.value = false }
}

function open(mode: Editor, record?: Shift, change?: Change) {
  if (!schedule.value || !applied.value || !scopeMatches.value) return
  const room = schedule.value.rooms[0]
  const date = applied.value.start
  selected.value = record
  selectedChange.value = change
  Object.assign(shift, { roomId: record?.room_id ?? room?.id, templateId: undefined, code: record?.shift_code ?? 'A',
    businessDate: record?.business_date ?? date, start: record?.start.slice(0, 16) ?? `${date}T09:00`,
    end: record?.end.slice(0, 16) ?? `${date}T18:00`,
    people: record ? record.participants.map(person => ({ memberId: person.member_id ?? undefined, share: person.performance_share ?? '' })) : [{ share: '' }],
  })
  Object.assign(member, { roomId: room?.id, employeeId: undefined, role: 'HOST', from: date, to: room?.valid_to ?? '' })
  Object.assign(template, { roomId: room?.id, code: 'A', start: '', end: '', from: date, to: room?.valid_to ?? '', overnight: false })
  writeKey = crypto.randomUUID()
  note.value = ''
  approve.value = 'APPROVE'
  formError.value = ''
  formStaffing.value = undefined
  changeStaffingAdopted.value = false
  changeStaffingReason.value = ''
  notice.value = ''
  if (mode === 'release') {
    const requiresChoice = publishable.value.some(item => needsStaffingReview(item) || staffingBlocks(item))
    releaseShiftIds.value = requiresChoice ? [] : publishable.value.map(item => item.id)
    for (const id of Object.keys(releaseStaffing)) delete releaseStaffing[Number(id)]
    releaseNeedsReload.value = false
    reviewedShiftIds.value = []
  }
  editor.value = mode
}

function confirmLeave() {
  if (saving.value || staffingSavingId.value) return false
  const unsavedStaffing = editor.value === 'release'
    ? !!note.value.trim() || Object.values(releaseStaffing).some(draft => !!draft.reason.trim())
    : editor.value === 'change' && !!changeStaffingReason.value.trim()
  return !unsavedStaffing || window.confirm('本次说明尚未保存。确定离开？')
}

function closeEditor() {
  if (confirmLeave()) editor.value = undefined
}

defineExpose({ confirmLeave })

function selectReleaseShift(item: Shift, checked: boolean) {
  if (staffingBlocks(item)) return
  if (checked) {
    releaseShiftIds.value = [...releaseShiftIds.value, item.id]
    releaseStaffing[item.id] ??= { reason: '' }
  } else {
    releaseShiftIds.value = releaseShiftIds.value.filter(id => id !== item.id)
    if (releaseStaffing[item.id]) releaseStaffing[item.id].fingerprint = undefined
  }
}

function adoptStaffing(item: Shift, checked: boolean) {
  if (releaseStaffing[item.id]) releaseStaffing[item.id].fingerprint = checked ? item.staffing_review?.fingerprint ?? undefined : undefined
}

function canSaveStaffing(item: Shift) {
  const draft = releaseStaffing[item.id]
  return !!item.staffing_review?.fingerprint && draft?.fingerprint === item.staffing_review.fingerprint && !!draft.reason.trim()
}

function showStaffingValidation(result: object, release: boolean) {
  if (!('staffing_validation' in result) || result.staffing_validation !== true) return false
  const validation = result as StaffingValidation
  formError.value = validation.staffing_message
  if (release) releaseNeedsReload.value = true
  else {
    formStaffing.value = validation.staffing_review ?? undefined
    changeStaffingAdopted.value = false
  }
  return true
}

async function reloadReleaseStaffing(updated?: { shiftId: number; revision: number }) {
  // 保留已填说明。其他人改动的班次版本须重新选择，当前用户刚保存的复核可沿用。
  const previous = new Map(selectedReleaseShifts.value.map(item => [item.id, item.revision_no]))
  if (updated) previous.set(updated.shiftId, updated.revision)
  else for (const review of Object.values(releaseStaffing)) review.fingerprint = undefined
  releaseNeedsReload.value = true
  if (!await reload(true) || !scopeMatches.value) {
    formError.value = '暂时无法重读人员来源，请重试。'
    return
  }
  const retained = selectedReleaseShifts.value.filter(item => !staffingBlocks(item) && previous.get(item.id) === item.revision_no)
  releaseShiftIds.value = retained.map(item => item.id)
  for (const item of retained) releaseStaffing[item.id] ??= { reason: '' }
  releaseNeedsReload.value = false
  formError.value = retained.length < previous.size ? '已重新读取排班。请核对班次版本，再选择需要发布的班次。' : ''
}

async function saveStaffing(item: Shift) {
  if (!releaseShiftIds.value.includes(item.id) || !canSaveStaffing(item) || saving.value || staffingSavingId.value || releaseNeedsReload.value || loading.value) return
  const draft = releaseStaffing[item.id]
  staffingSavingId.value = item.id
  formError.value = ''
  try {
    const result = await request<{ id: number; revision_no: number } | StaffingValidation>(`/api/preview/shifts/${item.id}/staffing-review/`, 'POST', {
      base_revision_no: item.revision_no, fingerprint: draft.fingerprint, reason: draft.reason.trim(),
    })
    if (showStaffingValidation(result, true) || !('revision_no' in result)) return
    reviewedShiftIds.value = [...reviewedShiftIds.value, item.id]
    draft.fingerprint = undefined
    draft.reason = ''
    await reloadReleaseStaffing({ shiftId: item.id, revision: result.revision_no })
  } catch (failure) {
    if (failure instanceof ApiError && [400, 409].includes(failure.status)) {
      releaseNeedsReload.value = true
      formError.value = '排班版本或人员来源已变化。请重读后核对所选班次。'
    } else formError.value = errorMessage(failure)
  } finally { staffingSavingId.value = undefined }
}

function changeRoom() {
  shift.templateId = undefined
  shift.people = [{ share: '' }]
}

function updateRoomEnd(target: typeof member | typeof template) {
  target.to = schedule.value?.rooms.find(room => room.id === target.roomId)?.valid_to ?? ''
}

function participants() {
  return shift.people.map(person => {
    const entry = eligibleMembers.value.find(item => item.id === person.memberId)
    if (!entry) throw new Error('请为每行选择该直播间的有效人员角色。')
    return { member_id: entry.id, employee_id: entry.employee_id, role_code: entry.role_code,
      performance_share: person.share.trim() || undefined }
  })
}

async function submit() {
  if (!editor.value || !applied.value || !schedule.value || saving.value) return
  const mode = editor.value
  const scope = applied.value
  formError.value = ''
  saving.value = true
  try {
    if (mode === 'member') {
      if (!member.roomId || !member.employeeId || !member.from) throw new Error('请选择直播间、员工和角色，并填写生效日期。')
      await request('/api/preview/schedule-room-members/', 'POST', { project_id: scope.projectId, project_room_id: member.roomId,
        employee_id: member.employeeId, role_code: member.role, valid_from: member.from, valid_to: member.to || undefined })
    } else if (mode === 'template') {
      if (!template.roomId || !template.start || !template.end || !template.from) throw new Error('请选择直播间，并填写模板的时段和生效日期。')
      await request('/api/preview/shift-templates/', 'POST', { project_room_id: template.roomId, shift_code: template.code,
        start_time: template.start, end_time: template.end, end_day_offset: template.overnight ? 1 : 0,
        valid_from: template.from, valid_to: template.to || undefined })
    } else if (mode === 'create') {
      if (!shift.roomId || !shift.businessDate || (!shift.templateId && (!shift.start || !shift.end))) throw new Error('请选择直播间、业务日期及模板，或填写计划时段。')
      if (shift.businessDate < scope.start || shift.businessDate > scope.end) throw new Error('请在当前查询范围内选择业务日。')
      const timing = shift.templateId ? { template_id: shift.templateId } : {
        shift_code: shift.code, planned_start_at: shift.start, planned_end_at: shift.end,
      }
      const result = await request<Shift | StaffingValidation>('/api/preview/shifts/', 'POST', { project_room_id: shift.roomId, shift_key: writeKey,
        business_date: shift.businessDate, participants: participants(), ...timing })
      if (showStaffingValidation(result, false)) return
    } else if (mode === 'change' || mode === 'cancel') {
      if (!selected.value || !note.value.trim()) throw new Error('请填写调整原因。')
      const timing = mode === 'change' ? { planned_start_at: shift.start, planned_end_at: shift.end, participants: participants() } : {}
      const candidate = changeStaffingCandidate.value
      if (candidate && !changeStaffingReady.value) throw new Error('请选择采用当前人员来源并填写人员复核说明。')
      const staffing = candidate ? { staffing_fingerprint: candidate.fingerprint, staffing_reason: changeStaffingReason.value.trim() } : {}
      const result = await request<{ review_status_code: string } | StaffingValidation>(`/api/preview/shifts/${selected.value.id}/revision/`, 'POST', {
        base_revision_no: selected.value.revision_no, reason: note.value.trim(), cancel: mode === 'cancel', ...timing, ...staffing,
      })
      if (showStaffingValidation(result, false)) return
      if ('review_status_code' in result && result.review_status_code === 'PENDING') notice.value = '调整已提交，等待审核。'
    } else if (mode === 'review') {
      if (!selectedChange.value || !note.value.trim()) throw new Error('请填写审核说明。')
      const result = await request<{ id: number } | StaffingValidation>(`/api/preview/shift-changes/${selectedChange.value.id}/review/`, 'POST', {
        approve: approve.value === 'APPROVE', review_note: note.value.trim(),
      })
      if (showStaffingValidation(result, false)) return
    } else {
      if (!releaseReady.value) throw new Error('请选择可发布班次，采用当前人员来源并填写所需的复核说明。')
      const published = await request<{ id: number } | StaffingValidation>('/api/preview/schedule-releases/', 'POST', { project_id: scope.projectId, date_from: scope.start, date_to: scope.end,
        release_code: schedule.value.release?.release_code ?? writeKey, base_revision_no: schedule.value.release?.revision_no ?? 0,
        shifts: selectedReleaseShifts.value.map(item => ({ id: item.id, revision_no: item.revision_no })), publish_note: note.value.trim(),
      })
      if (showStaffingValidation(published, true) || !('id' in published)) return
      releaseId.value = published.id
    }
    notice.value ||= mode === 'release' ? '排班已发布，已保存发布快照。' : '已保存。'
    editor.value = undefined
    await reload()
  } catch (failure) {
    if (mode === 'release' && failure instanceof ApiError && [400, 409].includes(failure.status)) {
      releaseNeedsReload.value = true
      formError.value = '排班版本或人员来源已变化。请重读后核对所选班次。'
    } else if (['create', 'change', 'review'].includes(mode) && failure instanceof ApiError && failure.status === 409 && failure.code.startsWith('staffing_')) {
      formError.value = '所选人员的已确认任用或任职无法覆盖计划时段。请核对人员档案或调整班次。'
    } else formError.value = failure instanceof Error && failure.constructor === Error ? failure.message : errorMessage(failure)
  } finally { saving.value = false }
}
</script>

<template>
  <div class="page-heading"><h1>计划排班</h1></div>
  <a-alert v-if="error" class="business-alert" type="error" show-icon :message="error" />
  <a-alert v-if="notice" class="business-alert" type="success" show-icon role="status" :message="notice" />
  <a-empty v-if="!projects.length && !error" description="没有可排班的项目" />
  <template v-else>
    <a-form class="business-panel business-row" layout="vertical" @submit="reload()">
      <a-form-item label="项目" html-for="schedule-project">
        <a-select id="schedule-project" v-model:value="projectId" aria-label="项目" :options="options(projects)" show-search option-filter-prop="label" placeholder="选择项目" @change="reload()" />
      </a-form-item>
      <a-form-item label="起始业务日" html-for="schedule-start"><a-input id="schedule-start" v-model:value="dates.start" type="date" /></a-form-item>
      <a-form-item label="截止业务日" html-for="schedule-end"><a-input id="schedule-end" v-model:value="dates.end" type="date" /></a-form-item>
      <a-button type="primary" html-type="submit" :loading="loading">查询排班</a-button>
    </a-form>

    <section class="business-panel business-table" aria-label="计划班次列表">
      <div class="business-actions">
        <a-button :disabled="!scopeMatches || !schedule?.rooms.length" @click="open('member')">添加直播间人员</a-button>
        <a-button :disabled="!scopeMatches || !schedule?.rooms.length" @click="open('template')">新建班次模板</a-button>
        <a-button type="primary" :disabled="!scopeMatches || !schedule?.rooms.length" @click="open('create')">新建班次</a-button>
        <a-button :disabled="!scopeMatches || !publishable.length" @click="open('release')">发布排班</a-button>
        <a-tag v-if="schedule?.release" color="success">已发布 V{{ schedule.release.revision_no }}</a-tag>
      </div>
      <a-table row-key="id" :columns="columns" :data-source="schedule?.items ?? []" :loading="loading" :pagination="false" :scroll="{ x: 960 }" :locale="{ emptyText: '当前日期范围没有班次' }">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'date'">{{ record.business_date }} · {{ record.shift_code }} 班</template>
          <template v-else-if="column.key === 'times'">{{ displayedTimes(record.start) }}<br>{{ displayedTimes(record.end) }}</template>
          <template v-else-if="column.key === 'people'">
            {{ record.participants.map((item: ShiftPerson) => `${item.employee_name} · ${item.role_name}`).join('、') }}
            <div v-if="record.staffing_review?.issues.length" class="staffing-row">
              <a-tag :color="staffingBlocks(record) ? 'error' : 'warning'">{{ staffingBlocks(record) ? '人员变动阻断' : '人员变动待复核' }}</a-tag>
              <ScheduleStaffingIssues :issues="record.staffing_review.issues" />
            </div>
          </template>
          <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'PUBLISHED' ? 'success' : 'default'">{{ statuses[record.status_code] }} · V{{ record.revision_no }}</a-tag>
          <div v-else-if="column.key === 'actions'" class="business-actions">
            <a-button type="link" size="small" :disabled="record.status_code === 'CANCELLED'" @click="open('change', record)">编辑</a-button>
            <a-button type="link" size="small" danger :disabled="record.status_code === 'CANCELLED'" @click="open('cancel', record)">取消班次</a-button>
          </div>
        </template>
      </a-table>
    </section>
    <section v-if="schedule?.pending_changes.length" class="business-panel" aria-label="待审核调班">
      <h2>待审核调班</h2>
      <ul class="business-list">
        <li v-for="change in schedule.pending_changes" :key="change.id" class="business-actions">
          <span>{{ change.reason }}</span><a-button size="small" @click="open('review', undefined, change)">审核调班</a-button>
        </li>
      </ul>
    </section>
    <section v-if="scopeMatches && schedule" class="business-panel business-table" aria-labelledby="release-history-heading">
      <h2 id="release-history-heading" class="release-heading">发布与通知</h2>
      <p v-if="!schedule.release_history.length" class="muted release-note">当前日期范围暂无已发布的排班。</p>
      <template v-else>
        <a-form class="business-row release-toolbar" layout="vertical">
          <a-form-item label="排班发布版本" html-for="schedule-release-version">
            <a-select id="schedule-release-version" v-model:value="releaseId" aria-label="排班发布版本"
              :options="releaseOptions" @change="loadRelease" />
          </a-form-item>
          <a-button :disabled="!selectedRelease" @click="openNotification('intent')">登记通知</a-button>
        </a-form>
        <p class="muted release-note">手工登记计划通知和渠道实际回执。表内显示最近一次回执。</p>
        <p v-if="selectedRelease?.publish_note" class="release-note">{{ selectedRelease.publish_note }}</p>
        <a-alert v-if="releaseError" class="business-alert" type="error" show-icon role="alert" :message="releaseError">
          <template #action><a-button size="small" @click="loadRelease">重试</a-button></template>
        </a-alert>
        <details v-if="releaseDetails" class="release-snapshot">
          <summary>查看发布快照（{{ releaseDetails.published_shifts.length }} 条）</summary>
          <p v-if="selectedRelease" class="muted release-note">发布编号 {{ selectedRelease.release_code }}</p>
          <ul class="business-list">
            <li v-for="row in releaseDetails.published_shifts" :key="row.id">
              <strong>{{ row.business_date }} · {{ row.shift_code }} 班 · {{ row.room_name }}</strong>
              <a-tag class="snapshot-tag">{{ statuses[row.status_code] }} · 班次 V{{ row.revision_no }}</a-tag>
              <div>{{ releaseTime(row.start_at) }} 至 {{ releaseTime(row.end_at) }}</div>
              <div class="muted">{{ row.people.map(person => `${person.name} · ${person.role_name}`).join('、') }}</div>
              <details v-if="row.staffing_review" class="staffing-snapshot">
                <summary>{{ row.staffing_review.mode === 'RECONFIRMED' ? '发布时人员复核' : '发布时人员来源' }}</summary>
                <div class="muted">{{ releaseTime(row.staffing_review.reviewed_at) }}</div>
                <p v-if="row.staffing_review.reason" class="staffing-reason">{{ row.staffing_review.reason }}</p>
                <ScheduleStaffingIssues :participants="row.staffing_review.participants" />
              </details>
            </li>
          </ul>
        </details>
        <a-table row-key="id" :columns="notificationColumns" :data-source="releaseDetails?.items ?? []"
          :loading="releaseLoading" :pagination="{ pageSize: 12, showSizeChanger: false }" :scroll="{ x: 830 }"
          :locale="{ emptyText: '该发布版本暂无通知记录' }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'recipient'">
              <strong>{{ triggers.find(item => item.value === record.trigger_code)?.label }}</strong><br>
              <span>{{ record.recipient_key }}</span><br><span class="muted">{{ record.channel_code }}</span>
            </template>
            <span v-else-if="column.key === 'planned'">{{ releaseTime(record.scheduled_at) }}</span>
            <template v-else-if="column.key === 'status'">
              <a-tag :color="notificationStatuses[record.status_code as NotificationStatus].color">
                {{ notificationStatuses[record.status_code as NotificationStatus].label }}
              </a-tag><br>
              <span class="muted">已尝试 {{ record.attempt_count }} 次</span>
            </template>
            <template v-else-if="column.key === 'evidence'">
              <div v-if="record.sent_at">发送于 {{ releaseTime(record.sent_at) }}</div>
              <div v-if="record.external_message_key" class="muted">回执 {{ record.external_message_key }}</div>
              <span v-if="record.last_error" class="muted">最近失败 {{ record.last_error }}</span>
              <span v-if="!record.sent_at && !record.last_error" class="muted">—</span>
            </template>
            <a-button v-else-if="column.key === 'action' && ['PENDING', 'FAILED'].includes(record.status_code)"
              type="link" size="small" @click="openNotification('receipt', record)">登记回执</a-button>
          </template>
        </a-table>
      </template>
    </section>
  </template>

  <a-modal wrap-class-name="business-dialog" :open="!!notificationEditor" :width="640"
    :title="notificationEditor === 'intent' ? '登记通知' : '登记回执'"
    :ok-text="notificationEditor === 'intent' ? '保存通知' : '保存回执'" :confirm-loading="notificationSaving"
    :mask-closable="false" :keyboard="!notificationSaving" @ok="saveNotification"
    @cancel="!notificationSaving && (notificationEditor = undefined)">
    <a-alert v-if="notificationError" class="business-alert" type="error" show-icon role="alert" :message="notificationError" />
    <p class="muted">发布 V{{ selectedRelease?.revision_no }} · {{ selectedRelease?.is_current ? '当前版本' : '历史版本' }} · {{ selectedRelease?.date_from }} 至 {{ selectedRelease?.date_to }}</p>
    <p v-if="notificationTarget" class="muted release-note">{{ notificationTarget.channel_code }} · {{ notificationTarget.recipient_key }}</p>
    <a-form class="business-grid" layout="vertical" :disabled="notificationSaving" @submit="saveNotification">
      <template v-if="notificationEditor === 'intent'">
        <a-form-item label="触发类型" html-for="notification-trigger" required>
          <a-select id="notification-trigger" v-model:value="notificationDraft.trigger" aria-label="触发类型"
            :options="triggers" :get-popup-container="popupContainer" placeholder="选择通知触发类型" />
        </a-form-item>
        <a-form-item label="渠道" html-for="notification-channel" required>
          <a-input id="notification-channel" v-model:value="notificationDraft.channel" :maxlength="32" placeholder="填写已知渠道标识" />
        </a-form-item>
        <a-form-item label="接收对象标识" html-for="notification-recipient" required>
          <a-input id="notification-recipient" v-model:value="notificationDraft.recipient" :maxlength="128" placeholder="填写已核对的接收对象标识" />
        </a-form-item>
        <a-form-item label="计划通知时刻（北京时间）" html-for="notification-scheduled" required>
          <a-input id="notification-scheduled" v-model:value="notificationDraft.scheduledAt" type="datetime-local" step="1" />
        </a-form-item>
      </template>
      <template v-else>
        <a-form-item label="回执状态" html-for="notification-status" required>
          <a-select id="notification-status" v-model:value="notificationDraft.status" aria-label="回执状态"
            :options="receiptOptions" :get-popup-container="popupContainer" placeholder="选择实际回执状态" />
        </a-form-item>
        <a-form-item label="尝试序号" html-for="notification-attempt">
          <a-input id="notification-attempt" :value="receiptAttempt" readonly placeholder="选择回执状态后显示" />
        </a-form-item>
        <template v-if="notificationDraft.status === 'SENT'">
          <a-form-item label="实际发送时刻（北京时间）" html-for="notification-sent" required>
            <a-input id="notification-sent" v-model:value="notificationDraft.sentAt" type="datetime-local" step="0.001" />
          </a-form-item>
          <a-form-item label="外部回执编号" html-for="notification-external">
            <a-input id="notification-external" v-model:value="notificationDraft.externalKey" :maxlength="128" />
          </a-form-item>
        </template>
        <a-form-item v-else-if="notificationDraft.status === 'FAILED'" label="错误摘要" html-for="notification-error" required>
          <a-textarea id="notification-error" v-model:value="notificationDraft.lastError" :rows="2" :maxlength="256"
            placeholder="填写裁剪后的失败原因" />
        </a-form-item>
      </template>
    </a-form>
  </a-modal>
  <a-modal wrap-class-name="business-dialog" :open="!!editor" :title="editor && labels[editor]" :ok-text="editor && actionText[editor]" :confirm-loading="saving"
    :ok-button-props="{ disabled: (editor === 'release' && !releaseReady) || (editor === 'change' && !changeStaffingReady) }" :cancel-button-props="{ disabled: !!staffingSavingId }"
    :mask-closable="false" :keyboard="!saving && !staffingSavingId" :width="680" @ok="submit" @cancel="closeEditor">
    <a-alert v-if="formError" class="business-alert" type="error" show-icon role="alert" :message="formError" />
    <a-button v-if="editor === 'release' && releaseNeedsReload" :loading="loading" :disabled="!!staffingSavingId" @click="reloadReleaseStaffing()">重读人员来源</a-button>
    <a-form layout="vertical" :disabled="saving" @submit="submit">
      <template v-if="editor === 'create' || editor === 'change'">
        <div class="business-grid">
          <a-form-item label="直播间" html-for="shift-room" required>
            <a-select id="shift-room" v-model:value="shift.roomId" aria-label="直播间" :disabled="editor === 'change'" :options="options(schedule?.rooms)" :get-popup-container="popupContainer" placeholder="选择直播间" @change="changeRoom" />
          </a-form-item>
          <a-form-item label="班次业务日" html-for="shift-day" required><a-input id="shift-day" v-model:value="shift.businessDate" :disabled="editor === 'change'" type="date" @change="changeRoom" /></a-form-item>
          <a-form-item v-if="editor === 'create'" label="班次模板" html-for="shift-template">
            <a-select id="shift-template" v-model:value="shift.templateId" aria-label="班次模板" allow-clear :get-popup-container="popupContainer" placeholder="选择模板，或手动填写时段"
              :options="eligibleTemplates.map(item => ({ value: item.id, label: `${item.shift_code} 班 · ${item.start_time.slice(0, 5)}–${item.end_time.slice(0, 5)}${item.end_day_offset ? '（次日结束）' : ''}` }))" />
          </a-form-item>
          <a-form-item v-if="editor === 'create' && !shift.templateId" label="班次编码" html-for="shift-code" required>
            <a-select id="shift-code" v-model:value="shift.code" aria-label="班次编码" :options="codes" :get-popup-container="popupContainer" />
          </a-form-item>
          <template v-if="!shift.templateId">
            <a-form-item label="计划开始" html-for="shift-start" required><a-input id="shift-start" v-model:value="shift.start" type="datetime-local" /></a-form-item>
            <a-form-item label="计划结束" html-for="shift-end" required><a-input id="shift-end" v-model:value="shift.end" type="datetime-local" /></a-form-item>
          </template>
        </div>
        <a-alert v-if="!eligibleMembers.length" class="business-alert" type="info" message="该直播间在所选业务日缺少已确认人员，请先添加直播间人员。" show-icon />
        <div v-for="(person, index) in shift.people" :key="index" class="business-person">
          <a-form-item :label="`计划人员 ${index + 1}`" :html-for="`shift-person-${index}`" required>
            <a-select :id="`shift-person-${index}`" v-model:value="person.memberId" :aria-label="`计划人员 ${index + 1}`" show-search option-filter-prop="label" :get-popup-container="popupContainer"
              :options="eligibleMembers.map(item => ({ value: item.id, label: `${item.name} · ${item.role_name}` }))" placeholder="选择员工及房间角色" />
          </a-form-item>
          <a-form-item v-if="eligibleMembers.find(item => item.id === person.memberId)?.role_code === 'HOST'" :label="`主播份额 ${index + 1}`" :html-for="`shift-share-${index}`">
            <a-input :id="`shift-share-${index}`" v-model:value="person.share" inputmode="decimal" placeholder="例如 0.5 表示 50%" />
          </a-form-item>
          <a-button v-if="shift.people.length > 1" type="link" @click="shift.people.splice(index, 1)">移除</a-button>
        </div>
        <a-button size="small" :disabled="shift.people.length >= 12" @click="shift.people.push({ share: '' })">增加人员</a-button>
      </template>

      <section v-if="formStaffing && ['create', 'change', 'review'].includes(editor ?? '')" class="staffing-source" aria-label="人员来源核对">
        <ScheduleStaffingIssues :issues="formStaffing.issues" />
        <template v-if="changeStaffingCandidate">
          <ScheduleStaffingIssues :participants="changeStaffingCandidate.participants" />
          <a-checkbox v-model:checked="changeStaffingAdopted">采用当前人员来源</a-checkbox>
          <a-form-item label="人员复核说明" html-for="change-staffing-reason" required>
            <a-textarea id="change-staffing-reason" v-model:value="changeStaffingReason" :rows="2" :maxlength="2000" />
          </a-form-item>
        </template>
        <p v-if="editor === 'review'" class="muted staffing-time">可在审核决定中选择驳回，再按当前人员来源提交新的调整。</p>
      </section>

      <template v-if="editor === 'member' || editor === 'template'">
        <div class="business-grid" v-if="editor === 'member'">
          <a-form-item label="直播间" html-for="member-room" required><a-select id="member-room" v-model:value="member.roomId" aria-label="直播间" :options="options(schedule?.rooms)" :get-popup-container="popupContainer" @change="updateRoomEnd(member)" /></a-form-item>
          <a-form-item label="员工" html-for="member-employee" required><a-select id="member-employee" v-model:value="member.employeeId" aria-label="员工" :options="options(employees)" :get-popup-container="popupContainer" show-search option-filter-prop="label" placeholder="选择员工" /></a-form-item>
          <a-form-item label="房间角色" html-for="member-role" required><a-select id="member-role" v-model:value="member.role" aria-label="房间角色" :options="roles" :get-popup-container="popupContainer" /></a-form-item>
          <a-form-item label="生效日期" html-for="member-from" required><a-input id="member-from" v-model:value="member.from" type="date" /></a-form-item>
          <a-form-item label="截止日期（不含当日）" html-for="member-to"><a-input id="member-to" v-model:value="member.to" type="date" /></a-form-item>
        </div>
        <div class="business-grid" v-else>
          <a-form-item label="直播间" html-for="template-room" required><a-select id="template-room" v-model:value="template.roomId" aria-label="直播间" :options="options(schedule?.rooms)" :get-popup-container="popupContainer" @change="updateRoomEnd(template)" /></a-form-item>
          <a-form-item label="班次编码" html-for="template-code" required><a-select id="template-code" v-model:value="template.code" aria-label="班次编码" :options="codes" :get-popup-container="popupContainer" /></a-form-item>
          <a-form-item label="开始时间" html-for="template-start" required><a-input id="template-start" v-model:value="template.start" type="time" /></a-form-item>
          <a-form-item label="结束时间" html-for="template-end" required><a-input id="template-end" v-model:value="template.end" type="time" /></a-form-item>
          <a-form-item label="生效日期" html-for="template-from" required><a-input id="template-from" v-model:value="template.from" type="date" /></a-form-item>
          <a-form-item label="截止日期（不含当日）" html-for="template-to"><a-input id="template-to" v-model:value="template.to" type="date" /></a-form-item>
          <a-checkbox v-model:checked="template.overnight">次日结束</a-checkbox>
        </div>
      </template>

      <fieldset v-if="editor === 'release'" class="staffing-release">
        <legend>选择发布班次</legend>
        <p class="muted" role="status">{{ applied?.start }} 至 {{ applied?.end }} · 已选择 {{ selectedReleaseShifts.length }} 条班次</p>
        <ul class="business-list staffing-release-list">
          <li v-for="item in publishable" :key="item.id">
            <div role="group" :aria-label="shiftLabel(item)">
              <div class="business-actions">
                <a-checkbox :checked="releaseShiftIds.includes(item.id)" :disabled="staffingBlocks(item) || loading || !!staffingSavingId || releaseNeedsReload"
                  @change="selectReleaseShift(item, $event.target.checked)">{{ shiftLabel(item) }}</a-checkbox>
                <a-tag v-if="staffingBlocks(item)" color="error">人员变动阻断</a-tag>
                <a-tag v-else-if="needsStaffingReview(item)" color="warning">人员变动待复核</a-tag>
                <a-tag v-else-if="reviewedShiftIds.includes(item.id)" color="success">人员复核已保存</a-tag>
              </div>
              <p class="muted staffing-time">{{ displayedTimes(item.start) }} 至 {{ displayedTimes(item.end) }} · {{ statuses[item.status_code] }} V{{ item.revision_no }}</p>
              <ScheduleStaffingIssues :issues="item.staffing_review?.issues" />
              <p v-if="staffingBlocks(item)" class="staffing-time">请从班次列表编辑或取消此班次。</p>
              <div v-if="needsStaffingReview(item) && releaseShiftIds.includes(item.id) && releaseStaffing[item.id]" class="staffing-source">
                <ScheduleStaffingIssues :participants="item.staffing_review?.participants" />
                <a-checkbox :checked="!!releaseStaffing[item.id].fingerprint && releaseStaffing[item.id].fingerprint === item.staffing_review?.fingerprint"
                  :disabled="loading || !!staffingSavingId || releaseNeedsReload" @change="adoptStaffing(item, $event.target.checked)">采用当前人员来源</a-checkbox>
                <a-form-item label="人员复核说明" :html-for="`staffing-reason-${item.id}`" required>
                  <a-textarea :id="`staffing-reason-${item.id}`" v-model:value="releaseStaffing[item.id].reason" :rows="2" :maxlength="2000" :disabled="!!staffingSavingId" />
                </a-form-item>
                <a-button :disabled="!canSaveStaffing(item) || loading || !!staffingSavingId || releaseNeedsReload" :loading="staffingSavingId === item.id"
                  @click="saveStaffing(item)">保存人员复核</a-button>
              </div>
            </div>
          </li>
        </ul>
      </fieldset>
      <a-form-item v-if="editor === 'review'" label="审核决定" html-for="shift-approve">
        <a-select id="shift-approve" v-model:value="approve" aria-label="审核决定" :options="[{ value: 'APPROVE', label: '通过' }, { value: 'REJECT', label: '驳回' }]" :get-popup-container="popupContainer" />
      </a-form-item>
      <a-form-item v-if="editor && ['change', 'cancel', 'review', 'release'].includes(editor)" :label="editor === 'release' ? '发布说明' : editor === 'review' ? '审核说明' : '调整原因'" html-for="shift-note" :required="editor !== 'release'">
        <a-textarea id="shift-note" v-model:value="note" :rows="2" :maxlength="2000" />
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<style scoped>
.release-heading { margin: 0 0 12px; font-size: 17px; font-weight: 600; }
.release-toolbar .ant-form-item { flex-basis: 280px; max-width: 420px; }
.release-note { margin: 12px 0; overflow-wrap: anywhere; }
.release-snapshot { margin: 12px 0; }
.release-snapshot summary { width: fit-content; color: var(--primary); cursor: pointer; }
.snapshot-tag { margin-inline-start: 8px; }
.staffing-row, .staffing-snapshot { margin-top: 8px; }
.staffing-release { min-width: 0; margin: 0 0 16px; padding: 0; border: 0; }
.staffing-release legend { padding: 0; margin-bottom: 4px; font-size: 15px; font-weight: 600; }
.staffing-release-list { margin: 0; }
.staffing-release-list > li { overflow-wrap: anywhere; }
.staffing-time { margin: 4px 0 0; }
.staffing-source { display: grid; gap: 8px; margin-top: 8px; padding-inline-start: 12px; border-inline-start: 2px solid var(--line); }
.staffing-source .ant-form-item { margin-bottom: 0; }
.staffing-source .ant-btn { justify-self: start; }
.staffing-reason { margin: 8px 0; overflow-wrap: anywhere; white-space: pre-wrap; }
@media (max-width: 600px) {
  .staffing-release .ant-checkbox-wrapper, .staffing-source .ant-btn { min-height: 44px; align-items: center; }
}
</style>
