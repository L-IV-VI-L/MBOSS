<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import type { RoleMergePolicy } from './role-merge'

interface NamedRecord {
  id: number
  name: string
}

interface Room extends NamedRecord {
  room_code: string
}

interface Employee extends NamedRecord {
  employee_no: string | null
}

interface PlanVersion extends NamedRecord {
  version_no: number
  input_codes: string[]
  role_merge_policy: RoleMergePolicy | null
}

interface Options {
  today: string
  target_month: string
  clients: NamedRecord[]
  departments: NamedRecord[]
  rooms: Room[]
  employees: Employee[]
  plan_versions: PlanVersion[]
}

interface Project extends NamedRecord {
  project_code: string
  client_name: string
  department_name: string
  starts_on: string
  ends_on?: string | null
  status_code: string
  rooms: Room[]
  target: {
    period_month: string
    target_gsv: string | null
    target_settlement: string | null
    target_roi: string | null
  } | null
}

type Commission = 'rate' | 'amount' | 'note'
type BindingScope = 'ROOM' | 'PROJECT' | 'MANAGED_PROJECTS'
type Step = 0 | 1 | 2
type Selection = { label: string; value: number }
type BindingResult = { id: number; version_no: number; actual: string }
type CurrentBinding = { id: number; plan_version_id: number; label: string; valid_from: string; valid_to: string | null }

const statusOptions = [
  { value: 'ONGOING', label: '存续' },
  { value: 'ENDED', label: '结束' },
]
const commissionOptions = [
  { value: 'rate', label: '按比例' },
  { value: 'amount', label: '按金额' },
  { value: 'note', label: '按文字约定' },
]
const roomRoles = [
  { value: 'HOST', label: '主播' },
  { value: 'CONTROL', label: '场控' },
  { value: 'OPERATOR', label: '运营' },
  { value: 'CONTENT', label: '内容' },
  { value: 'PM', label: 'PM' },
]
const projectRoles = [
  { value: 'MANAGER', label: '部门经理' },
  { value: 'GENERAL_MANAGER', label: '总经理' },
  { value: 'DEPUTY_GENERAL_MANAGER', label: '副总经理' },
]
const scopes = [
  { value: 'ROOM', label: '直播间角色' },
  { value: 'PROJECT', label: '品牌项目管理岗' },
  { value: 'MANAGED_PROJECTS', label: '所管品牌项目' },
]
const settlementSampleLabels: Record<string, string> = { project_settlement: '品牌结款实际', target_settlement: '结款目标' }
const steps = [
  { title: '基本资料' },
  { title: '首月目标' },
  { title: '绩效方案' },
]
const columns = [
  { key: 'project', title: '项目', width: 200 },
  { key: 'scope', title: '客户与部门', width: 175 },
  { key: 'rooms', title: '直播间', width: 200 },
  { key: 'target', title: '首月目标', width: 235 },
  { key: 'status', title: '状态', width: 85 },
  { key: 'actions', title: '操作', width: 115 },
]

function newOpening(today = '') {
  return {
    name: '',
    client_id: undefined as number | undefined,
    department_id: undefined as number | undefined,
    room_ids: [] as number[],
    leader_id: undefined as number | undefined,
    host_ids: [] as number[],
    starts_on: today,
    ends_on: '',
    status_code: 'ONGOING',
    assessment_note: '',
    base_service_fee: '',
    commission: 'rate' as Commission,
    commission_rate: '',
    commission_amount: '',
    commission_note: '',
    target_gsv: '',
    target_settlement: '',
    target_roi: '',
  }
}

const options = ref<Options>()
const projects = ref<Project[]>([])
const loadingList = ref(true)
const loadingOptions = ref(true)
const listError = ref('')
const optionsError = ref('')
const formError = ref('')
const fieldIssue = ref<{ id: string; message: string }>()
const notice = ref('')
const step = ref<Step>()
const workingProject = ref<Project>()
const opening = reactive(newOpening())
const binding = reactive({
  scope: 'ROOM' as BindingScope,
  roomId: undefined as number | undefined,
  managerId: undefined as number | undefined,
  versionId: undefined as number | undefined,
  previousId: undefined as number | undefined,
  correction: '',
  role: 'HOST',
  startsOn: '',
  endsBefore: '',
  expected: '',
  inputs: {} as Record<string, string>,
})
const managementDraft = reactive({ open: false, startsOn: '', endsBefore: '' })
const managementNotice = ref('')
const saving = ref(false)
const bindingResult = ref<BindingResult>()
const currentBindings = ref<CurrentBinding[]>([])
const bindingLookupError = ref('')
const bindingLookup = ref(0)
const wizardHeading = ref<HTMLElement>()
const listHeading = ref<HTMLElement>()
let requestKey = ''
let openingBaseline = ''
let bindingBaseline = ''
let listRequest = 0

const clients = computed(() => options.value?.clients.map(toSelection) ?? [])
const departments = computed(() => options.value?.departments.map(toSelection) ?? [])
const roomOrder = new Intl.Collator('zh-CN', { numeric: true })
const rooms = computed(() => roomSelections(options.value?.rooms ?? []))
const people = computed(() => options.value?.employees.map(employee => ({
  value: employee.id,
  label: employee.employee_no ? employee.name + ' · ' + employee.employee_no : employee.name,
})) ?? [])
const previousBinding = computed(() => currentBindings.value.find(row => row.id === binding.previousId))
const versions = computed(() => options.value?.plan_versions.filter(version => {
  if (version.id === previousBinding.value?.plan_version_id) return false
  if (version.input_codes.includes('project_settlement') && binding.scope !== 'PROJECT') return false
  const policy = version.role_merge_policy
  return !policy || (binding.scope === 'ROOM' && policy.project_room_id === binding.roomId && policy.role_codes.includes(binding.role))
}).map(version => ({
  value: version.id,
  label: version.name + ' · V' + version.version_no,
})) ?? [])
const projectRooms = computed(() => roomSelections(workingProject.value?.rooms ?? []))
const bindingRoles = computed(() => binding.scope === 'ROOM' ? roomRoles : projectRoles)
const projectBindingEnd = computed(() => workingProject.value?.ends_on ? dayAfter(workingProject.value.ends_on) : undefined)
const maxBindingEnd = computed(() => binding.scope === 'MANAGED_PROJECTS' ? undefined : projectBindingEnd.value)
const inputCodes = computed(() => options.value?.plan_versions
  .find(version => version.id === binding.versionId)?.input_codes ?? [])
const canOpen = computed(() => clients.value.length > 0 && departments.value.length > 0
  && rooms.value.length > 0 && people.value.length > 0)

watch(() => binding.versionId, () => {
  binding.inputs = {}
  binding.expected = ''
  bindingResult.value = undefined
})
watch([() => step.value === 2 && binding.scope === 'ROOM' ? binding.roomId : undefined, () => binding.role, bindingLookup],
  async ([room, role], _, onCleanup) => {
    currentBindings.value = []
    if (binding.previousId) choosePreviousBinding(undefined)
    bindingLookupError.value = ''
    if (!room) return
    let current = true
    onCleanup(() => { current = false })
    try {
      const query = new URLSearchParams({ project_room_id: String(room), role_code: role })
      const result = await request<{ items: CurrentBinding[] }>(`/api/preview/bindings/?${query}`)
      if (current) currentBindings.value = result.items
    } catch (failure) {
      if (current) bindingLookupError.value = errorMessage(failure)
    }
  })
watch(versions, choices => {
  if (binding.versionId && !choices.some(item => item.value === binding.versionId)) binding.versionId = undefined
})
watch([opening, binding, managementDraft], () => { fieldIssue.value = undefined })

function toSelection(record: NamedRecord): Selection {
  return { value: record.id, label: record.name }
}

function roomSelections(records: Room[]): Selection[] {
  return [...records].sort((a, b) => roomOrder.compare(a.room_code, b.room_code))
    .map(room => ({ value: room.id, label: room.name + ' · ' + room.room_code }))
}

function monthName(value: string) {
  return value.slice(0, 7)
}

function dayAfter(day: string): string | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || day === '9999-12-31') return
  const date = new Date(day + 'T00:00:00Z')
  if (!Number.isFinite(date.getTime())) return
  date.setUTCDate(date.getUTCDate() + 1)
  return date.toISOString().slice(0, 10)
}

function displayTarget(value: string | null, unit: string) {
  return value === null ? '—' : `${formatDecimal(value)} ${unit}`
}

function focusHeading(target: typeof wizardHeading) {
  void nextTick(() => target.value?.focus())
}

function reportField(id: string, message: string) {
  fieldIssue.value = { id, message }
  void nextTick(() => document.getElementById(id)?.focus())
}

function fieldFeedback(id: string) {
  if (fieldIssue.value?.id !== id) return {}
  return { validateStatus: 'error' as const, help: fieldIssue.value.message }
}

async function loadProjects() {
  const requestId = ++listRequest
  loadingList.value = true
  listError.value = ''
  try {
    const { items } = await request<{ items: Project[] }>('/api/preview/projects/')
    if (requestId === listRequest) projects.value = items
  } catch (error) {
    if (requestId === listRequest) listError.value = errorMessage(error)
  } finally {
    if (requestId === listRequest) loadingList.value = false
  }
}

async function loadOptions() {
  loadingOptions.value = true
  optionsError.value = ''
  try {
    options.value = await request<Options>('/api/preview/options/')
  } catch (error) {
    optionsError.value = errorMessage(error)
  } finally {
    loadingOptions.value = false
  }
}

function startOpening() {
  if (!canOpen.value) return
  Object.assign(opening, newOpening(options.value?.today))
  requestKey = Array.from(window.crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
  openingBaseline = JSON.stringify(opening)
  formError.value = ''
  notice.value = ''
  step.value = 0
  focusHeading(wizardHeading)
}

function startBinding(project: Project, preserveNotice = false) {
  workingProject.value = project
  Object.assign(binding, {
    scope: 'ROOM',
    roomId: project.rooms.length === 1 ? project.rooms[0]?.id : undefined,
    managerId: undefined,
    versionId: undefined,
    previousId: undefined,
    correction: '',
    role: 'HOST',
    startsOn: defaultProjectDate(project),
    endsBefore: projectBindingEnd.value ?? '',
    expected: '',
    inputs: {},
  })
  managementDraft.open = false
  managementNotice.value = ''
  bindingBaseline = JSON.stringify(binding)
  bindingResult.value = undefined
  formError.value = ''
  if (!preserveNotice) notice.value = ''
  step.value = 2
  bindingLookup.value += 1
  focusHeading(wizardHeading)
}

function choosePreviousBinding(id?: number) {
  binding.previousId = id
  binding.correction = ''
  if (!workingProject.value) return
  const previous = previousBinding.value
  binding.startsOn = previous?.valid_from ?? defaultProjectDate(workingProject.value)
  binding.endsBefore = previous ? previous.valid_to ?? '' : projectBindingEnd.value ?? ''
}

function defaultProjectDate(project: Project) {
  const today = options.value?.today
  return today && today >= project.starts_on && (!project.ends_on || today <= project.ends_on) ? today : project.starts_on
}

function changeScope(value: BindingScope) {
  const previousScope = binding.scope
  binding.scope = value
  if (value === 'ROOM') binding.role = 'HOST'
  else if (previousScope === 'ROOM') binding.role = 'MANAGER'
  if (value === 'MANAGED_PROJECTS' && binding.endsBefore === projectBindingEnd.value) binding.endsBefore = ''
  if (previousScope === 'MANAGED_PROJECTS' && value !== previousScope && workingProject.value) {
    if (binding.startsOn < workingProject.value.starts_on || (projectBindingEnd.value && binding.startsOn >= projectBindingEnd.value)) {
      binding.startsOn = defaultProjectDate(workingProject.value)
    }
    if (projectBindingEnd.value && (!binding.endsBefore || binding.endsBefore > projectBindingEnd.value)) {
      binding.endsBefore = projectBindingEnd.value
    }
  }
  managementDraft.open = false
  managementNotice.value = ''
  formError.value = ''
}

function openManagementRegistration() {
  const project = workingProject.value
  if (!project || saving.value) return
  managementNotice.value = ''
  Object.assign(managementDraft, { open: true, startsOn: defaultProjectDate(project), endsBefore: projectBindingEnd.value ?? '' })
}

async function saveManagementRegistration() {
  const project = workingProject.value
  if (!project || saving.value || binding.scope !== 'MANAGED_PROJECTS') return
  formError.value = ''
  if (!binding.managerId) return reportField('project-bind-manager', '请选择管理人员。')
  if (!managementDraft.startsOn || managementDraft.startsOn < project.starts_on ||
    (projectBindingEnd.value && managementDraft.startsOn >= projectBindingEnd.value)) {
    return reportField('project-management-start', '管理关系生效日须在当前品牌项目期间内。')
  }
  if ((managementDraft.endsBefore && managementDraft.endsBefore <= managementDraft.startsOn) ||
    (projectBindingEnd.value && (!managementDraft.endsBefore || managementDraft.endsBefore > projectBindingEnd.value))) {
    return reportField('project-management-end', '请填写有效的管理关系截止日。')
  }
  saving.value = true
  try {
    await request('/api/preview/project-management-members/', 'POST', {
      project_id: project.id, employee_id: binding.managerId, role_code: binding.role,
      valid_from: managementDraft.startsOn, valid_to: managementDraft.endsBefore || undefined,
    })
    managementDraft.open = false
    managementNotice.value = '已登记当前品牌的管理关系。'
  } catch (error) { formError.value = '管理关系登记失败。' + errorMessage(error) }
  finally { saving.value = false }
}

function hasUnsavedOpening() {
  return (step.value === 0 || step.value === 1) && JSON.stringify(opening) !== openingBaseline
}

function hasUnsavedBinding() {
  return step.value === 2 && !bindingResult.value && JSON.stringify(binding) !== bindingBaseline
}

function confirmLeave() {
  if (saving.value) return false
  if (hasUnsavedOpening()) return window.confirm('放弃尚未提交的项目资料？')
  if (hasUnsavedBinding()) return window.confirm('放弃尚未确认的绩效方案配置？')
  return true
}

defineExpose({ confirmLeave })

function guardUnload(event: BeforeUnloadEvent) {
  if (!saving.value && !hasUnsavedOpening() && !hasUnsavedBinding()) return
  event.preventDefault()
  event.returnValue = ''
}

function returnToList() {
  if (!confirmLeave()) return
  step.value = undefined
  workingProject.value = undefined
  formError.value = ''
  fieldIssue.value = undefined
  focusHeading(listHeading)
}

function validDecimal(value: string, wholeDigits: number, decimalDigits: number) {
  const normalized = value.trim()
  const parts = /^(\d+)(?:\.(\d+))?$/.exec(normalized)
  return normalized.length <= 48 && parts !== null
    && (parts[1] ?? '').replace(/^0+/, '').length <= wholeDigits
    && (parts[2]?.length ?? 0) <= decimalDigits
}

function nextStep() {
  formError.value = ''
  fieldIssue.value = undefined
  if (!opening.name.trim()) return reportField('project-name', '请输入项目名称。')
  if (!opening.client_id) return reportField('project-client', '请选择客户。')
  if (!opening.department_id) return reportField('project-department', '请选择所属部门。')
  if (opening.room_ids.length < 1 || opening.room_ids.length > 20) {
    return reportField('project-rooms', '请选择 1 至 20 个直播间。')
  }
  if (!opening.leader_id) return reportField('project-leader', '请选择项目负责人。')
  if (opening.host_ids.length < 1 || opening.host_ids.length > 5) {
    return reportField('project-hosts', '请选择 1 至 5 名项目主播。')
  }
  if (!opening.starts_on) return reportField('project-starts', '请选择开始日期。')
  if (opening.ends_on && opening.ends_on < opening.starts_on) {
    return reportField('project-ends', '结束日期须与开始日期相同或晚于开始日期。')
  }
  if (!validDecimal(opening.base_service_fee, 16, 2)) {
    return reportField('project-fee', '基础服务费须为非负金额，最多 2 位小数。')
  }
  if (opening.commission === 'rate' && !validDecimal(opening.commission_rate, 4, 8)) {
    return reportField('project-commission-rate', '佣金率须为非负小数，最多 8 位小数。')
  }
  if (opening.commission === 'amount' && !validDecimal(opening.commission_amount, 16, 2)) {
    return reportField('project-commission-amount', '佣金金额须为非负金额，最多 2 位小数。')
  }
  if (opening.commission === 'note' && !opening.commission_note.trim()) {
    return reportField('project-commission-note', '请填写佣金约定。')
  }
  step.value = 1
  focusHeading(wizardHeading)
}

function previousStep() {
  formError.value = ''
  fieldIssue.value = undefined
  step.value = 0
  focusHeading(wizardHeading)
}

async function createProject() {
  if (saving.value || !options.value || !requestKey) return
  formError.value = ''
  fieldIssue.value = undefined
  if (!validDecimal(opening.target_gsv, 16, 6)) {
    return reportField('project-target-gsv', 'GSV 目标须为非负金额，最多 6 位小数。')
  }
  if (!validDecimal(opening.target_settlement, 16, 2)) {
    return reportField('project-target-settlement', '结款目标须为非负金额，最多 2 位小数。')
  }
  if (!validDecimal(opening.target_roi, 16, 6)) {
    return reportField('project-target-roi', 'ROI 目标须为非负倍数，最多 6 位小数。')
  }

  const { commission, commission_rate, commission_amount, commission_note, assessment_note, ends_on, ...values } = opening
  const commissionValue = {
    rate: { commission_rate: commission_rate.trim() },
    amount: { commission_amount: commission_amount.trim() },
    note: { commission_note: commission_note.trim() },
  }
  saving.value = true
  try {
    const project = await request<Project>('/api/preview/projects/', 'POST', {
      ...values,
      ...commissionValue[commission],
      request_key: requestKey,
      name: opening.name.trim(),
      target_month: options.value.target_month,
      base_service_fee: opening.base_service_fee.trim(),
      target_gsv: opening.target_gsv.trim(),
      target_settlement: opening.target_settlement.trim(),
      target_roi: opening.target_roi.trim(),
      ...(ends_on && { ends_on }),
      ...(assessment_note.trim() && { assessment_note: assessment_note.trim() }),
    })
    projects.value = [project, ...projects.value.filter(row => row.id !== project.id)]
    notice.value = '项目 ' + project.project_code + ' 已创建，首月目标已保存。'
    startBinding(project, true)
    void loadProjects()
  } catch (error) {
    formError.value = errorMessage(error)
  } finally {
    saving.value = false
  }
}

async function confirmBinding() {
  if (saving.value || !workingProject.value) return
  formError.value = ''
  fieldIssue.value = undefined
  bindingResult.value = undefined
  const managed = binding.scope === 'MANAGED_PROJECTS'
  const scopeId = managed ? binding.managerId : binding.scope === 'ROOM' ? binding.roomId : workingProject.value.id
  if (!scopeId) return managed ? reportField('project-bind-manager', '请选择管理人员。')
    : reportField('project-bind-room', '请选择适用的直播间。')
  if (binding.previousId && (!previousBinding.value || !binding.correction.trim())) {
    return reportField('project-bind-correction', '请核对原绑定并填写更正原因。')
  }
  if (!binding.versionId) return reportField('project-bind-version', '请选择绩效方案版本。')
  if (!binding.startsOn) return reportField('project-bind-date', '请选择生效日期。')
  if (!managed && (binding.startsOn < workingProject.value.starts_on
    || (maxBindingEnd.value && binding.startsOn >= maxBindingEnd.value))) {
    return reportField('project-bind-date', '生效日期须在项目期间内。')
  }
  if ((binding.endsBefore && binding.endsBefore <= binding.startsOn)
    || (maxBindingEnd.value && (!binding.endsBefore || binding.endsBefore > maxBindingEnd.value))) {
    return reportField('project-bind-end', managed ? '截止日期须晚于生效日期。' : '截止日期须晚于生效日期，且不晚于项目结束日期的次日。')
  }
  const decimal = /^-?\d+(?:\.\d+)?$/
  const inputs: Record<string, string> = {}
  for (const [index, code] of inputCodes.value.entries()) {
    const value = binding.inputs[code]?.trim() ?? ''
    if (value.length > 48 || !decimal.test(value)) {
      return reportField(`project-bind-input-${index}`, '请填写十进制数。')
    }
    inputs[code] = value
  }
  const expected = binding.expected.trim()
  if (expected.length > 48 || !decimal.test(expected)) {
    return reportField('project-bind-expected', '请填写预期金额。')
  }

  saving.value = true
  try {
    bindingResult.value = await request<BindingResult>('/api/preview/bindings/', 'POST', {
      version_id: binding.versionId,
      scope_code: binding.scope,
      scope_id: scopeId,
      role_code: binding.role,
      valid_from: binding.startsOn,
      ...(binding.endsBefore && { valid_to: binding.endsBefore }),
      ...(binding.previousId && { supersedes_id: binding.previousId, change_reason: binding.correction.trim() }),
      samples: [{ inputs, expected }],
    })
  } catch (error) {
    formError.value = '绩效方案确认失败。' + errorMessage(error) + (managed
      ? ' 请核对样例结果、生效日期，以及该人员在该期间已确认的项目管理关系。'
      : ' 请核对样例结果、生效日期和角色。')
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  void loadProjects()
  void loadOptions()
  window.addEventListener('beforeunload', guardUnload)
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', guardUnload))
</script>

<template>
  <section class="projects-page" aria-labelledby="projects-title">
    <header class="projects-heading">
      <div>
        <h1 id="projects-title" ref="listHeading" tabindex="-1">项目管理</h1>
        <p class="projects-secondary">管理品牌项目、直播间、首月目标和绩效方案。</p>
      </div>
      <a-button v-if="step === undefined" type="primary" :disabled="!canOpen || loadingOptions" @click="startOpening">
        新建项目
      </a-button>
      <a-button v-else :disabled="saving" @click="returnToList">返回项目列表</a-button>
    </header>

    <a-alert v-if="notice" class="projects-alert" type="success" show-icon :message="notice" role="status" />
    <a-alert v-if="optionsError" class="projects-alert" type="error" show-icon
      :message="'选择项加载失败。' + optionsError">
      <template #action><a-button size="small" @click="loadOptions">重试加载选择项</a-button></template>
    </a-alert>
    <a-alert v-else-if="step === undefined && !loadingOptions && !canOpen" class="projects-alert"
      type="info" show-icon message="新建项目需要至少一个客户、部门、直播间和在职员工。" />

    <template v-if="step === undefined">
      <a-alert v-if="listError" class="projects-alert" type="error" show-icon :message="'项目列表加载失败。' + listError">
        <template #action><a-button size="small" @click="loadProjects">重试加载项目</a-button></template>
      </a-alert>
      <section v-else class="projects-panel projects-table" aria-labelledby="projects-list-title">
        <header class="projects-table-header">
          <div>
            <h2 id="projects-list-title">品牌项目列表</h2>
            <p v-if="!loadingList && projects.length" class="projects-secondary">已加载 {{ projects.length }} 个项目</p>
          </div>
          <a-button :loading="loadingList" @click="loadProjects">刷新列表</a-button>
        </header>
        <a-table :columns="columns" :data-source="projects" row-key="id" :loading="loadingList"
          :pagination="false" :scroll="{ x: 1010 }" size="middle">
          <template #emptyText>
            <span v-if="loadingList" role="status">正在加载项目…</span>
            <a-empty v-else description="尚无品牌项目" />
          </template>
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'project'">
              <strong class="projects-record-name">{{ record.name }}</strong>
              <span class="projects-secondary projects-record-code">{{ record.project_code }}</span>
            </template>
            <template v-else-if="column.key === 'scope'">
              {{ record.client_name }}
              <span class="projects-secondary">{{ record.department_name }}</span>
            </template>
            <div v-else-if="column.key === 'rooms'" class="projects-room-tags">
              <a-tag v-for="room in record.rooms" :key="room.id">{{ room.name }}</a-tag>
              <span v-if="!record.rooms.length">—</span>
            </div>
            <div v-else-if="column.key === 'target' && record.target" class="projects-targets">
              <span class="projects-secondary">{{ monthName(record.target.period_month) }}</span>
              <dl>
                <div><dt>GSV</dt><dd>{{ displayTarget(record.target.target_gsv, '元') }}</dd></div>
                <div><dt>结款</dt><dd>{{ displayTarget(record.target.target_settlement, '元') }}</dd></div>
                <div><dt>ROI</dt><dd>{{ displayTarget(record.target.target_roi, '倍') }}</dd></div>
              </dl>
            </div>
            <span v-else-if="column.key === 'target'" class="projects-secondary">暂无目标</span>
            <a-tag v-else-if="column.key === 'status'" :color="record.status_code === 'ONGOING' ? 'green' : undefined">
              {{ record.status_code === 'ONGOING' ? '存续' : '结束' }}
            </a-tag>
            <a-button v-else-if="column.key === 'actions'" type="link" class="projects-row-action"
              :disabled="loadingOptions || !options" @click="startBinding(record)">配置绩效</a-button>
          </template>
        </a-table>
      </section>
    </template>

    <section v-else class="projects-panel projects-wizard" aria-labelledby="project-form-title">
      <a-steps class="projects-steps" :items="steps" :current="step" size="small" />
      <h2 id="project-form-title" ref="wizardHeading" tabindex="-1">
        {{ step === 0 ? '填写项目基本资料' : step === 1 ? '填写首月目标' : '配置绩效方案' }}
      </h2>
      <a-alert v-if="formError" class="projects-alert" type="error" show-icon :message="formError" />

      <a-form v-if="step === 0" layout="vertical" @submit="nextStep">
        <fieldset class="projects-section">
          <legend>项目与人员</legend>
          <p class="projects-section-note">项目编号将在创建后自动生成。</p>
          <div class="projects-grid">
            <a-form-item label="项目名称" html-for="project-name" v-bind="fieldFeedback('project-name')" required>
              <a-input id="project-name" v-model:value="opening.name" :maxlength="128" autocomplete="off" placeholder="输入品牌项目名称" />
            </a-form-item>
            <a-form-item label="客户" html-for="project-client" v-bind="fieldFeedback('project-client')" required>
              <a-select id="project-client" v-model:value="opening.client_id" aria-label="客户" show-search
                option-filter-prop="label" :options="clients" placeholder="请选择客户" />
            </a-form-item>
            <a-form-item label="所属部门" html-for="project-department" v-bind="fieldFeedback('project-department')" required>
              <a-select id="project-department" v-model:value="opening.department_id" aria-label="所属部门" show-search
                option-filter-prop="label" :options="departments" placeholder="请选择部门" />
            </a-form-item>
            <a-form-item label="直播间" html-for="project-rooms" extra="可选 1 至 20 个。" v-bind="fieldFeedback('project-rooms')" required>
              <a-select id="project-rooms" v-model:value="opening.room_ids" aria-label="直播间" mode="multiple"
                show-search option-filter-prop="label" :options="rooms" placeholder="按名称或编号搜索并选择" />
            </a-form-item>
            <a-form-item label="项目负责人" html-for="project-leader" v-bind="fieldFeedback('project-leader')" required>
              <a-select id="project-leader" v-model:value="opening.leader_id" aria-label="项目负责人" show-search
                option-filter-prop="label" :options="people" placeholder="按姓名或工号搜索并选择" />
            </a-form-item>
            <a-form-item label="项目主播" html-for="project-hosts" extra="可选 1 至 5 名。" v-bind="fieldFeedback('project-hosts')" required>
              <a-select id="project-hosts" v-model:value="opening.host_ids" aria-label="项目主播" mode="multiple"
                show-search option-filter-prop="label" :options="people" placeholder="按姓名或工号搜索并选择" />
            </a-form-item>
          </div>
        </fieldset>
        <fieldset class="projects-section">
          <legend>项目周期</legend>
          <div class="projects-grid">
            <a-form-item label="开始日期" html-for="project-starts" v-bind="fieldFeedback('project-starts')" required>
              <a-input id="project-starts" v-model:value="opening.starts_on" type="date" />
            </a-form-item>
            <a-form-item label="结束日期" html-for="project-ends" v-bind="fieldFeedback('project-ends')">
              <a-input id="project-ends" v-model:value="opening.ends_on" type="date" :min="opening.starts_on" />
            </a-form-item>
            <a-form-item label="项目状态" html-for="project-status" required>
              <a-select id="project-status" v-model:value="opening.status_code" aria-label="项目状态" :options="statusOptions" />
            </a-form-item>
          </div>
        </fieldset>
        <fieldset class="projects-section">
          <legend>费用与考核</legend>
          <div class="projects-grid">
            <a-form-item label="基础服务费" html-for="project-fee" v-bind="fieldFeedback('project-fee')" required>
              <a-input id="project-fee" v-model:value="opening.base_service_fee" inputmode="decimal" suffix="元" placeholder="输入费用" />
            </a-form-item>
            <a-form-item label="佣金形式" html-for="project-commission" required>
              <a-select id="project-commission" v-model:value="opening.commission" aria-label="佣金形式" :options="commissionOptions" />
            </a-form-item>
            <a-form-item v-if="opening.commission === 'rate'" label="佣金率" html-for="project-commission-rate"
              extra="按小数填写，例如 5% 填 0.05。" v-bind="fieldFeedback('project-commission-rate')" required>
              <a-input id="project-commission-rate" v-model:value="opening.commission_rate" inputmode="decimal" placeholder="输入比例小数" />
            </a-form-item>
            <a-form-item v-else-if="opening.commission === 'amount'" label="佣金金额" html-for="project-commission-amount" v-bind="fieldFeedback('project-commission-amount')" required>
              <a-input id="project-commission-amount" v-model:value="opening.commission_amount" inputmode="decimal" suffix="元" placeholder="输入佣金金额" />
            </a-form-item>
            <a-form-item v-else label="佣金约定" html-for="project-commission-note" v-bind="fieldFeedback('project-commission-note')" required>
              <a-input id="project-commission-note" v-model:value="opening.commission_note" :maxlength="4000" placeholder="输入合同约定" />
            </a-form-item>
            <a-form-item class="projects-full-field" label="考核标准" html-for="project-assessment">
              <a-textarea id="project-assessment" v-model:value="opening.assessment_note" :maxlength="4000"
                :auto-size="{ minRows: 2, maxRows: 5 }" placeholder="输入考核口径或标准（选填）" />
            </a-form-item>
          </div>
        </fieldset>
        <footer class="projects-form-actions"><a-button type="primary" html-type="submit">下一步</a-button></footer>
      </a-form>

      <a-form v-else-if="step === 1 && options" layout="vertical" :disabled="saving" @submit="createProject">
        <dl class="projects-summary">
          <div><dt>项目名称</dt><dd>{{ opening.name }}</dd></div>
          <div><dt>目标月份</dt><dd>{{ monthName(options.target_month) }}</dd></div>
        </dl>
        <div class="projects-grid projects-grid-targets">
          <a-form-item label="GSV 目标" html-for="project-target-gsv" v-bind="fieldFeedback('project-target-gsv')" required>
            <a-input id="project-target-gsv" v-model:value="opening.target_gsv" inputmode="decimal" suffix="元" placeholder="输入 GSV 金额" />
          </a-form-item>
          <a-form-item label="结款目标" html-for="project-target-settlement" v-bind="fieldFeedback('project-target-settlement')" required>
            <a-input id="project-target-settlement" v-model:value="opening.target_settlement" inputmode="decimal" suffix="元" placeholder="输入结款金额" />
          </a-form-item>
          <a-form-item label="ROI 目标" html-for="project-target-roi" v-bind="fieldFeedback('project-target-roi')" required>
            <a-input id="project-target-roi" v-model:value="opening.target_roi" inputmode="decimal" suffix="倍" placeholder="输入 ROI 倍数" />
          </a-form-item>
        </div>
        <footer class="projects-form-actions">
          <a-button :disabled="saving" @click="previousStep">上一步</a-button>
          <a-button type="primary" html-type="submit" :loading="saving">创建项目</a-button>
        </footer>
      </a-form>

      <template v-else-if="workingProject">
        <dl class="projects-summary">
          <div><dt>项目名称</dt><dd>{{ workingProject.name }}</dd></div>
          <div><dt>项目编号</dt><dd>{{ workingProject.project_code }}</dd></div>
        </dl>
        <a-alert v-if="versions.length === 0" class="projects-alert" type="info" show-icon
          message="暂无可选的绩效方案版本。" />
        <template v-else-if="bindingResult">
          <a-alert class="projects-alert" type="success" show-icon role="status"
            :message="'绩效方案已确认 · 试算金额 ¥' + bindingResult.actual" />
          <footer class="projects-form-actions">
            <a-button type="primary" @click="startBinding(workingProject, true)">继续配置绩效</a-button>
          </footer>
        </template>
        <a-form v-else layout="vertical" :disabled="saving" @submit="managementDraft.open ? saveManagementRegistration() : confirmBinding()">
          <div class="projects-grid">
            <a-form-item label="适用范围" html-for="project-bind-scope" required>
              <a-select id="project-bind-scope" :value="binding.scope" aria-label="适用范围"
                :options="scopes" @update:value="changeScope" />
            </a-form-item>
            <a-form-item v-if="binding.scope === 'ROOM'" label="直播间" html-for="project-bind-room" v-bind="fieldFeedback('project-bind-room')" required>
              <a-select id="project-bind-room" v-model:value="binding.roomId" aria-label="直播间" :options="projectRooms"
                :placeholder="projectRooms.length ? '请选择项目下的直播间' : '此项目暂无可配置绩效的直播间'" />
            </a-form-item>
            <a-form-item v-if="binding.scope === 'MANAGED_PROJECTS'" label="管理人员" html-for="project-bind-manager"
              v-bind="fieldFeedback('project-bind-manager')" required>
              <a-select id="project-bind-manager" v-model:value="binding.managerId" aria-label="管理人员" :options="people"
                show-search option-filter-prop="label" placeholder="从员工目录选择管理人员" @change="managementNotice = ''" />
            </a-form-item>
            <a-form-item label="业务角色" html-for="project-bind-role" required>
              <a-select id="project-bind-role" v-model:value="binding.role" aria-label="业务角色" :options="bindingRoles" @change="managementNotice = ''" />
            </a-form-item>
            <a-form-item v-if="currentBindings.length" label="更正已确认绑定" html-for="project-bind-previous"
              extra="选择要更正的绑定版本。生效区间沿用该版本。">
              <a-select id="project-bind-previous" :value="binding.previousId" aria-label="更正已确认绑定" allow-clear
                :options="currentBindings.map(row => ({ value: row.id, label: row.label }))"
                placeholder="选择原绑定，或留空登记新期间" @update:value="choosePreviousBinding" />
            </a-form-item>
            <a-form-item label="绩效方案版本" html-for="project-bind-version" v-bind="fieldFeedback('project-bind-version')" required>
              <a-select id="project-bind-version" v-model:value="binding.versionId" aria-label="绩效方案版本" show-search
                option-filter-prop="label" :options="versions" placeholder="请选择绩效方案版本" />
            </a-form-item>
            <a-form-item label="生效日期" html-for="project-bind-date" v-bind="fieldFeedback('project-bind-date')" required>
              <a-input id="project-bind-date" v-model:value="binding.startsOn" type="date" :readonly="!!previousBinding"
                :min="binding.scope === 'MANAGED_PROJECTS' ? undefined : workingProject.starts_on"
                :max="binding.scope === 'MANAGED_PROJECTS' ? undefined : workingProject.ends_on ?? undefined" />
            </a-form-item>
            <a-form-item label="截止日期" html-for="project-bind-end" :required="!!maxBindingEnd"
              extra="生效日期当天开始适用，截止日期当天停止适用。" v-bind="fieldFeedback('project-bind-end')">
              <a-input id="project-bind-end" v-model:value="binding.endsBefore" type="date" :readonly="!!previousBinding"
                :min="binding.startsOn ? dayAfter(binding.startsOn) : undefined" :max="maxBindingEnd" />
            </a-form-item>
          </div>
          <div v-if="bindingLookupError" class="business-actions">
            <p role="alert" class="muted">{{ bindingLookupError }}</p>
            <a-button @click="bindingLookup += 1">重读已确认绑定</a-button>
          </div>
          <a-form-item v-if="previousBinding" label="绑定更正原因" html-for="project-bind-correction"
            v-bind="fieldFeedback('project-bind-correction')" required>
            <a-textarea id="project-bind-correction" v-model:value="binding.correction" :maxlength="2000" :rows="2" />
          </a-form-item>
          <fieldset v-if="binding.scope === 'MANAGED_PROJECTS'" class="projects-sample">
            <legend>项目管理关系</legend>
            <p class="muted">所管项目按该员工在相应期间已确认的品牌项目管理关系确定。</p>
            <a-alert v-if="managementNotice" class="projects-alert" type="success" role="status" show-icon :message="managementNotice" />
            <a-button v-if="!managementDraft.open" :disabled="!binding.managerId" @click="openManagementRegistration">登记当前品牌管理关系</a-button>
            <template v-else>
              <p class="muted">为所选管理人员登记当前品牌「{{ workingProject.name }}」的角色关系。</p>
              <div class="projects-grid">
                <a-form-item label="管理关系生效日" html-for="project-management-start" v-bind="fieldFeedback('project-management-start')" required>
                  <a-input id="project-management-start" v-model:value="managementDraft.startsOn" type="date"
                    :min="workingProject.starts_on" :max="workingProject.ends_on ?? undefined" />
                </a-form-item>
                <a-form-item label="管理关系截止日（不含）" html-for="project-management-end" v-bind="fieldFeedback('project-management-end')"
                  :required="!!projectBindingEnd">
                  <a-input id="project-management-end" v-model:value="managementDraft.endsBefore" type="date"
                    :min="managementDraft.startsOn ? dayAfter(managementDraft.startsOn) : undefined" :max="projectBindingEnd" />
                </a-form-item>
              </div>
              <div class="projects-form-actions">
                <a-button @click="managementDraft.open = false">取消登记</a-button>
                <a-button :loading="saving" @click="saveManagementRegistration">保存管理关系</a-button>
              </div>
            </template>
          </fieldset>
          <fieldset v-if="binding.versionId" class="projects-sample">
            <legend>试算样例</legend>
            <div class="projects-grid">
              <a-form-item v-for="(code, index) in inputCodes" :key="code" :label="settlementSampleLabels[code] ?? code"
                :html-for="'project-bind-input-' + index" v-bind="fieldFeedback('project-bind-input-' + index)" required>
                <a-input :id="'project-bind-input-' + index" v-model:value="binding.inputs[code]" inputmode="decimal" placeholder="输入样例数值" />
              </a-form-item>
              <a-form-item label="预期金额" html-for="project-bind-expected" v-bind="fieldFeedback('project-bind-expected')" required>
                <a-input id="project-bind-expected" v-model:value="binding.expected" inputmode="decimal" suffix="元" placeholder="输入预计试算金额" />
              </a-form-item>
            </div>
          </fieldset>
          <footer class="projects-form-actions">
            <a-button type="primary" html-type="submit" :disabled="managementDraft.open" :loading="saving">试算并确认</a-button>
          </footer>
        </a-form>
      </template>
    </section>
  </section>
</template>

<style scoped>
.projects-page {
  min-width: 0;
}
.projects-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px 20px;
  margin-bottom: 24px;
}
.projects-heading h1 {
  margin-bottom: 4px;
}
.projects-heading p {
  margin-bottom: 0;
}
.projects-secondary {
  display: block;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.65;
}
.projects-panel {
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--surface);
}
.projects-table {
  overflow: hidden;
}
.projects-table-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--line);
}
.projects-table-header h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
}
.projects-table-header p {
  margin: 4px 0 0;
}
.projects-record-name {
  font-weight: 600;
  overflow-wrap: anywhere;
}
.projects-record-code {
  font-variant-numeric: tabular-nums;
}
.projects-room-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.projects-room-tags :deep(.ant-tag) {
  margin-inline-end: 0;
  max-width: 100%;
  white-space: normal;
  overflow-wrap: anywhere;
}
.projects-row-action {
  padding-inline: 0;
}
.projects-targets dl {
  margin: 4px 0 0;
}
.projects-targets dl div {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 8px;
  margin-top: 4px;
}
.projects-targets dt {
  color: var(--muted);
}
.projects-targets dd {
  margin: 0;
  text-align: end;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.projects-wizard {
  padding: 28px;
}
.projects-steps {
  margin-bottom: 24px;
  padding-bottom: 20px;
  border-bottom: 1px solid var(--line);
}
.projects-wizard h2 {
  margin-bottom: 18px;
}
.projects-wizard :deep(.ant-form-item) {
  margin-bottom: 20px;
}
.projects-alert {
  margin-bottom: 16px;
}
.projects-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 24px;
}
.projects-grid-targets {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.projects-section {
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.projects-section + .projects-section {
  margin-top: 12px;
}
.projects-section legend {
  float: none;
  width: auto;
  margin-bottom: 8px;
  color: var(--ink);
  font-size: 17px;
  font-weight: 600;
}
.projects-section-note {
  margin: 0 0 16px;
  color: var(--muted);
  font-size: 13px;
}
.projects-full-field {
  grid-column: 1 / -1;
}
.projects-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 28px;
  padding: 12px 16px;
  margin: 0 0 18px;
  border-radius: 8px;
  background: var(--canvas);
}
.projects-summary dt {
  margin-bottom: 3px;
  color: var(--muted);
  font-size: 12px;
}
.projects-summary dd {
  margin: 0;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.projects-form-actions {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}
.projects-sample {
  min-width: 0;
  margin: 0 0 12px;
  padding: 8px 12px 0;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.projects-sample legend {
  float: none;
  width: auto;
  margin-bottom: 0;
  padding-inline: 4px;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}
@media (max-width: 680px) {
  .projects-table-header {
    padding: 12px 16px;
  }
  .projects-wizard {
    padding: 16px;
  }
  .projects-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
