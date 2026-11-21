<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { ApiError, errorMessage, request } from '../platform/api'
import PositionCatalog, { type CatalogDepartment, type CatalogPosition, type CatalogTab } from './PositionCatalog.vue'
import EmployeeProfileDialog from './EmployeeProfileDialog.vue'
import RosterWorkbookImport from './RosterWorkbookImport.vue'

interface PreviewOptions {
  today: string
  departments: CatalogDepartment[]
  positions: CatalogPosition[]
  employment_types: { value: string; label: string }[]
}

interface RosterEntry {
  id: number
  employee_id: number
  full_name: string
  employee_no: string
  hired_on: string
  left_on: string | null
  department_id?: number | null
  department_name: string | null
  position_id: number | null
  position_name: string | null
  position_grade_level: number | null
  employment_type_code: string | null
}

type RosterFilterKind = 'department' | 'position' | 'project'
type RosterFilterOption = { id: number; label: string }
type EmploymentState = 'ACTIVE' | 'LEFT'

interface RosterSearch {
  asOf: string
  query: string
  employmentState: EmploymentState
  department?: number
  position?: number
  project?: number
  gradeMin?: number | null
  gradeMax?: number | null
  hiredFrom: string
  hiredTo: string
}

interface FilterOptions {
  rows: RosterFilterOption[]
  selected?: RosterFilterOption
  hasMore: boolean
  loading: boolean
  failure: string
  generation: number
}

interface EmploymentResult {
  id: number
  employee_id: number
  employee_no: string
}

interface FormerEmployment {
  employee_id: number
  full_name: string
  employee_no: string
  left_on: string
}

type Mode = 'hire' | 'transfer' | 'leave' | 'rehire' | 'regularize'
type GradeChange = 'keep' | 'set' | 'clear'

const gradeChanges = [
  { value: 'keep', label: '沿用原岗级' },
  { value: 'set', label: '填写新岗级' },
  { value: 'clear', label: '清空岗级' },
]

const modes = {
  hire: { title: '新增员工', action: '保存并入职', date: '入职日期', success: '员工档案及首次任用已保存。' },
  transfer: { title: '转岗', action: '确认转岗', date: '转岗生效日', success: '转岗已登记。' },
  leave: { title: '离职', action: '确认离职', date: '最后在职日', success: '离职已登记，最后在职日仍计入花名册。' },
  rehire: { title: '再入职', action: '确认再入职', date: '再入职日期', success: '再入职已登记，沿用原员工档案。' },
  regularize: { title: '员工转正', action: '确认转正', date: '转正生效日', success: '转正已登记。' },
}

const baseColumns = [
  { title: '员工 / 工号', key: 'employee', width: 208 },
  { title: '部门', dataIndex: 'department_name', width: 132 },
  { title: '岗位', dataIndex: 'position_name', width: 116 },
  { title: '岗级', dataIndex: 'position_grade_level', width: 72 },
  { title: '用工类型', dataIndex: 'employment_type_code', width: 104 },
  { title: '入职日期', dataIndex: 'hired_on', width: 120 },
]
const actionColumn = { title: '操作', key: 'actions', width: 192, fixed: 'right' as const }
const employmentStates = [
  { value: 'ACTIVE', label: '在职' },
  { value: 'LEFT', label: '已离职' },
]

const options = ref<PreviewOptions>()
const initialSearch: RosterSearch = { asOf: '', query: '', employmentState: 'ACTIVE', hiredFrom: '', hiredTo: '' }
const filters = reactive<RosterSearch>({ ...initialSearch })
const applied = ref<RosterSearch>({ ...initialSearch })
const showingLeft = computed(() => applied.value.employmentState === 'LEFT')
const rosterTitle = computed(() => showingLeft.value ? '已离职名单' : '在职名单')
const columns = computed(() => [
  ...baseColumns,
  ...(showingLeft.value ? [{ title: '最后在职日', dataIndex: 'left_on', width: 120 }] : []),
  actionColumn,
])
const filterKinds = [
  { kind: 'department', label: '部门筛选', placeholder: '全部部门' },
  { kind: 'position', label: '岗位筛选', placeholder: '全部岗位' },
  { kind: 'project', label: '品牌项目', placeholder: '全部品牌项目' },
] as const
const newFilterOptions = (): FilterOptions => ({ rows: [], hasMore: false, loading: false, failure: '', generation: 0 })
const filterOptions = reactive({
  department: newFilterOptions(), position: newFilterOptions(), project: newFilterOptions(),
})
const showAdvanced = ref(false)
const rows = ref<RosterEntry[]>([])
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const loading = ref(false)
const initializing = ref(true)
const listError = ref('')
const filterError = ref('')
const success = ref('')
const profileEntry = ref<RosterEntry>()
let listRequest = 0

function hasConditions(input: RosterSearch) {
  return !!(input.query || input.department || input.position || input.project || input.hiredFrom || input.hiredTo ||
    input.gradeMin != null || input.gradeMax != null)
}

async function loadRoster(nextPage = page.value) {
  if (!applied.value.asOf) return
  const requestId = ++listRequest
  page.value = nextPage
  const input = applied.value
  const params = new URLSearchParams({
    as_of: input.asOf, q: input.query, page: String(nextPage), employment_state: input.employmentState,
  })
  for (const [name, value] of Object.entries({
    department_id: input.department, position_id: input.position, project_id: input.project,
    grade_min: input.gradeMin, grade_max: input.gradeMax, hired_from: input.hiredFrom, hired_to: input.hiredTo,
  })) {
    if (value != null && value !== '') params.set(name, String(value))
  }
  loading.value = true
  listError.value = ''
  try {
    const data = await request<{ as_of: string; items: RosterEntry[]; total: number; page: number; page_size: number }>(
      `/api/preview/roster/?${params}`,
    )
    if (requestId !== listRequest) return
    rows.value = data.items
    applied.value.asOf = data.as_of
    page.value = data.page
    pageSize.value = data.page_size
    total.value = data.total
  } catch (error) {
    if (requestId !== listRequest) return
    rows.value = []
    total.value = 0
    listError.value = errorMessage(error)
  } finally {
    if (requestId === listRequest) loading.value = false
  }
}

async function initialize() {
  initializing.value = true
  listError.value = ''
  try {
    options.value = await request<PreviewOptions>('/api/preview/options/')
    filters.asOf = options.value.today
    await search()
  } catch (error) {
    listError.value = errorMessage(error)
  } finally {
    initializing.value = false
  }
}

function search() {
  if (!filters.asOf) return
  filterError.value = ''
  if (filters.gradeMin != null && filters.gradeMax != null && filters.gradeMin > filters.gradeMax) {
    filterError.value = '最高岗级须等于或高于最低岗级。'
    return
  }
  if (filters.hiredFrom && filters.hiredTo && filters.hiredFrom > filters.hiredTo) {
    filterError.value = '入职截止日须等于或晚于起始日。'
    return
  }
  applied.value = { ...filters, query: filters.query.trim() }
  return loadRoster(1)
}

function resetSearch() {
  if (!options.value) return
  Object.assign(filters, initialSearch, {
    asOf: options.value.today, department: undefined, position: undefined, project: undefined,
    gradeMin: undefined, gradeMax: undefined,
  })
  for (const { kind } of filterKinds) filterOptions[kind].selected = undefined
  return search()
}

async function searchFilterOptions(kind: RosterFilterKind, query = '') {
  const state = filterOptions[kind]
  const generation = ++state.generation
  state.loading = true
  state.failure = ''
  try {
    const params = new URLSearchParams({ kind, q: query.trim().slice(0, 128) })
    const result = await request<{ items: RosterFilterOption[]; has_more: boolean }>(
      `/api/preview/roster/filter-options/?${params}`,
    )
    if (generation !== state.generation) return
    state.rows = result.items
    state.hasMore = result.has_more
  } catch (error) {
    if (generation !== state.generation) return
    state.rows = []
    state.hasMore = false
    state.failure = errorMessage(error)
  } finally {
    if (generation === state.generation) state.loading = false
  }
}

function toggleAdvanced() {
  showAdvanced.value = !showAdvanced.value
  if (showAdvanced.value) {
    for (const { kind } of filterKinds) void searchFilterOptions(kind)
  }
}

function directoryChoices(kind: RosterFilterKind) {
  const { rows: found, selected } = filterOptions[kind]
  // 搜索下一批候选时保留已选择项的名称。
  const available = selected && !found.some(row => row.id === selected.id) ? [selected, ...found] : found
  return available.map(row => ({ value: row.id, label: row.label }))
}

function chooseFilterOption(kind: RosterFilterKind, id: number | undefined) {
  const state = filterOptions[kind]
  filters[kind] = id
  state.selected = state.rows.find(row => row.id === id) ?? (state.selected?.id === id ? state.selected : undefined)
  if (id === undefined) void searchFilterOptions(kind)
}

function rosterImported() {
  success.value = '首次入职导入已提交，可在花名册按工号核对。'
  void loadRoster()
}

function employmentTypeName(code: string | null) {
  return options.value?.employment_types.find(item => item.value === code)?.label ?? code ?? '—'
}

onMounted(initialize)

const mode = ref<Mode | null>(null)
const editor = computed(() => mode.value ? modes[mode.value] : null)
const needsAssignment = computed(() => mode.value === 'hire' || mode.value === 'transfer' || mode.value === 'rehire')
const selected = ref<RosterEntry | null>(null)
const employmentTypeOptions = computed(() => options.value?.employment_types.filter(item =>
  !(mode.value === 'transfer' && selected.value?.employment_type_code === 'PROBATION' && item.value === 'REGULAR'),
) ?? [])
const saving = ref(false)
const formError = ref('')
const attempted = ref(false)
const form = reactive({
  fullName: '',
  date: '',
  departmentId: undefined as number | undefined,
  positionId: undefined as number | undefined,
  employmentType: undefined as string | undefined,
  gradeChange: 'keep' as GradeChange,
  positionGrade: '',
  reason: '',
})
const showGradeEntry = computed(() => needsAssignment.value && (mode.value !== 'transfer' || form.gradeChange === 'set'))
const catalog = reactive({
  open: false,
  tab: 'departments' as CatalogTab,
  departmentId: undefined as number | undefined,
})
let initialForm = ''
let initialFormerNo = ''

const formerNo = ref('')
const former = ref<FormerEmployment | null>(null)
const lookingUp = ref(false)
const lookupError = ref('')
let lookupRequest = 0

watch(formerNo, () => {
  lookupRequest += 1
  former.value = null
  lookupError.value = ''
  lookingUp.value = false
}, { flush: 'sync' })

const departmentOptions = computed(() => options.value?.departments.map(item => ({
  label: item.name,
  value: item.id,
})) ?? [])
const positionOptions = computed(() => options.value?.positions
  .filter(item => item.department_id === form.departmentId)
  .map(item => ({ label: item.name, value: item.id })) ?? [])
const generatedNumberPattern = computed(() => {
  const department = options.value?.departments.find(item => item.id === form.departmentId)
  const position = options.value?.positions.find(item => item.id === form.positionId && item.department_id === department?.id)
  return department && position ? `${department.code.toUpperCase()}.${position.code.toUpperCase()}.流水号` : ''
})

function selectDepartment(departmentId: number) {
  form.departmentId = departmentId
  if (!positionOptions.value.some(item => item.value === form.positionId)) form.positionId = undefined
}

function openCatalog(tab: CatalogTab = 'departments', departmentId?: number) {
  if (!options.value) return
  catalog.tab = tab
  catalog.departmentId = departmentId
  catalog.open = true
}

function addDepartment(department: CatalogDepartment) {
  if (options.value) options.value.departments.push(department)
}

function addPosition(position: CatalogPosition) {
  if (options.value) options.value.positions.push(position)
}

function openEditor(action: Mode, entry: RosterEntry | null = null) {
  if (!options.value) return
  selected.value = entry
  formerNo.value = ''
  initialFormerNo = ''
  former.value = null
  lookupError.value = ''
  formError.value = ''
  attempted.value = false
  success.value = ''
  const departmentId = options.value.departments.some(item => item.id === entry?.department_id)
    ? entry?.department_id ?? undefined
    : undefined
  const positionId = options.value.positions.some(item => item.id === entry?.position_id && item.department_id === departmentId)
    ? entry?.position_id ?? undefined
    : undefined
  Object.assign(form, {
    fullName: '',
    date: options.value.today,
    departmentId,
    positionId,
    employmentType: entry?.employment_type_code ?? undefined,
    gradeChange: 'keep',
    positionGrade: '',
    reason: '',
  })
  initialForm = JSON.stringify(form)
  mode.value = action
}

function rehireFromRoster(entry: RosterEntry) {
  openEditor('rehire')
  if (mode.value !== 'rehire') return
  formerNo.value = entry.employee_no
  initialFormerNo = entry.employee_no
  void findFormerEmployment()
}

function closeEditor() {
  if (saving.value) return
  if ((JSON.stringify(form) !== initialForm || formerNo.value.trim() !== initialFormerNo) && !window.confirm('表单尚未保存。确定关闭吗？')) return
  lookupRequest += 1
  lookingUp.value = false
  mode.value = null
}

async function findFormerEmployment() {
  const code = formerNo.value.trim()
  if (!code) {
    lookupError.value = '请输入离职时使用的原工号。'
    return
  }
  const requestId = ++lookupRequest
  lookingUp.value = true
  lookupError.value = ''
  former.value = null
  try {
    const match = await request<FormerEmployment>(
      `/api/preview/former-employments/?${new URLSearchParams({ employee_no: code })}`,
    )
    if (requestId === lookupRequest) former.value = match
  } catch (error) {
    if (requestId !== lookupRequest) return
    lookupError.value = error instanceof ApiError && error.status === 404
      ? '未找到该工号对应的离职记录。'
      : errorMessage(error)
  } finally {
    if (requestId === lookupRequest) lookingUp.value = false
  }
}

const errors = computed(() => {
  const action = mode.value
  const dateLabel = editor.value?.date ?? '日期'
  let dateError = form.date ? '' : `请选择${dateLabel}。`
  if (form.date && action === 'leave' && selected.value && form.date < selected.value.hired_on) {
    dateError = '最后在职日不能早于入职日期。'
  }
  if (form.date && action === 'rehire' && former.value && form.date <= former.value.left_on) {
    dateError = '再入职日期须晚于上次最后在职日。'
  }
  if (form.date && action === 'regularize' && selected.value && (
    form.date <= selected.value.hired_on || (selected.value.left_on && form.date > selected.value.left_on)
  )) dateError = '转正生效日须晚于入职日，并落在本次任用期间内。'
  const gradeText = form.positionGrade.trim()
  const gradeNumber = Number(gradeText)
  let gradeError = ''
  if (showGradeEntry.value) {
    if (!gradeText && action === 'transfer') gradeError = '请输入新岗级，或选择清空岗级。'
    if (gradeText && (!/^-?[0-9]+$/.test(gradeText) || gradeNumber < -2147483648 || gradeNumber > 2147483647)) {
      gradeError = '岗级须为有效整数。'
    }
  }
  return {
    fullName: action === 'hire' && !form.fullName.trim() ? '请输入姓名。' : '',
    date: dateError,
    department: needsAssignment.value && !form.departmentId ? '请选择部门。' : '',
    position: needsAssignment.value && form.departmentId && !positionOptions.value.some(item => item.value === form.positionId)
      ? '请选择该部门的岗位。' : '',
    employmentType: needsAssignment.value && !form.employmentType ? '请选择用工类型。' : '',
    positionGrade: gradeError,
  }
})

async function save() {
  const action = mode.value
  if (saving.value || !action) return
  attempted.value = true
  formError.value = ''
  const firstInvalid = Object.entries(errors.value).find(([, error]) => error)
  if (firstInvalid) {
    await nextTick()
    const focusId = firstInvalid[0] === 'position' && !positionOptions.value.length
      ? 'roster-edit-position-maintain' : `roster-edit-${firstInvalid[0]}`
    document.getElementById(focusId)?.focus()
    return
  }
  if (action === 'rehire' && !former.value) return
  if ((action === 'transfer' || action === 'leave' || action === 'regularize') && !selected.value) return

  const assignment = {
    department_id: form.departmentId,
    position_id: form.positionId,
    employment_type_code: form.employmentType,
    // 沿用由服务按转岗生效日判断，显式清空与数值 0 各自提交。
    position_grade_level: action === 'transfer' && form.gradeChange === 'clear' ? null
      : showGradeEntry.value && form.positionGrade.trim() ? Number(form.positionGrade.trim()) : undefined,
  }
  const reason = form.reason.trim() || undefined
  const hire = { ...assignment, hired_on: form.date }
  saving.value = true
  try {
    let result: EmploymentResult
    switch (action) {
      case 'hire':
        result = await request('/api/preview/employees/', 'POST', { ...hire, full_name: form.fullName.trim() })
        break
      case 'rehire':
        result = await request(`/api/preview/employees/${former.value!.employee_id}/rehire/`, 'POST', hire)
        break
      case 'transfer':
        result = await request(`/api/preview/employments/${selected.value!.id}/transfer/`, 'POST', {
          ...assignment,
          effective_on: form.date,
          change_reason: reason,
        })
        break
      case 'leave':
        result = await request(`/api/preview/employments/${selected.value!.id}/leave/`, 'POST', {
          left_on: form.date,
          leave_reason: reason,
        })
        break
      case 'regularize':
        result = await request('/api/preview/employments/' + selected.value!.id + '/regularize/', 'POST', {
          effective_on: form.date, change_reason: reason,
        })
        break
    }
    mode.value = null
    success.value = modes[action].success
    if (action === 'hire' || action === 'rehire') success.value += ' 生成工号：' + result.employee_no
    if (action === 'transfer' || action === 'regularize') success.value += ' 当前工号：' + result.employee_no
    await loadRoster()
  } catch (error) {
    formError.value = errorMessage(error)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="page-heading roster-heading">
    <div>
      <h1>员工花名册</h1>
      <p>按基准日查询在职或已离职任用。</p>
    </div>
    <div class="roster-actions">
      <a-button :disabled="!options" @click="openCatalog('departments')">新建部门</a-button>
      <a-button :disabled="!options" @click="openEditor('rehire')">再入职</a-button>
      <RosterWorkbookImport v-if="options" :departments="options.departments" :positions="options.positions"
        :employment-types="options.employment_types" @imported="rosterImported" />
      <a-button type="primary" :disabled="!options" @click="openEditor('hire')">新增员工</a-button>
    </div>
  </div>

  <a-alert v-if="listError" :message="listError" type="error" show-icon class="form-alert" role="alert">
    <template #action>
      <a-button size="small" @click="options ? loadRoster() : initialize()">重试</a-button>
    </template>
  </a-alert>
  <a-alert
    v-if="success"
    :message="success"
    type="success"
    show-icon
    closable
    class="form-alert"
    role="status"
    @close="success = ''"
  />

  <section class="panel table-panel roster-panel" aria-labelledby="roster-title" :aria-busy="initializing || loading">
    <div class="table-toolbar">
      <h2 id="roster-title">{{ rosterTitle }}</h2>
      <a-button :disabled="!applied.asOf" :loading="loading" @click="loadRoster()">刷新</a-button>
    </div>

    <form class="roster-filters" @submit.prevent="search">
      <div class="roster-filter">
        <label for="roster-filter-date">{{ filters.employmentState === 'LEFT' ? '基准日期' : '在职日期' }}</label>
        <a-input id="roster-filter-date" name="as-of" v-model:value="filters.asOf" type="date" required />
      </div>
      <div class="roster-filter">
        <label for="roster-filter-state">任用状态</label>
        <a-select id="roster-filter-state" v-model:value="filters.employmentState" aria-label="任用状态"
          :options="employmentStates" />
      </div>
      <div class="roster-filter">
        <label for="roster-filter-query">姓名或工号</label>
        <a-input id="roster-filter-query" name="employee-search" v-model:value="filters.query"
          placeholder="例如 GROWTH.CONTROL.0001" autocomplete="off" allow-clear :maxlength="128" />
      </div>
      <div class="roster-actions">
        <a-button html-type="submit" :loading="loading" :disabled="!options || !filters.asOf">
          查询
        </a-button>
        <a-button :disabled="!options || loading" @click="resetSearch">重置</a-button>
        <a-button :disabled="!options" :aria-expanded="showAdvanced" aria-controls="roster-advanced"
          @click="toggleAdvanced">{{ showAdvanced ? '收起筛选' : '更多筛选' }}</a-button>
      </div>
      <div v-show="showAdvanced" id="roster-advanced" class="roster-advanced">
        <div v-for="{ kind, label, placeholder } in filterKinds" :key="kind" class="roster-filter">
          <label :for="`roster-filter-${kind}`">{{ label }}</label>
          <a-select :id="`roster-filter-${kind}`" :aria-label="label" :placeholder="placeholder"
            :value="filters[kind]" :options="directoryChoices(kind)" :loading="filterOptions[kind].loading"
            :filter-option="false" allow-clear show-search
            @search="searchFilterOptions(kind, $event)" @update:value="chooseFilterOption(kind, $event)">
            <template #notFoundContent>
              {{ filterOptions[kind].loading ? '正在读取…' : filterOptions[kind].failure || '没有匹配的选项' }}
            </template>
          </a-select>
          <p v-if="filterOptions[kind].failure" class="roster-filter-help" role="alert">
            {{ filterOptions[kind].failure }}
            <a-button type="link" size="small" @click="searchFilterOptions(kind)">重试</a-button>
          </p>
          <p v-else-if="filterOptions[kind].hasMore" class="roster-filter-help">可输入名称或编码缩小范围。</p>
        </div>
        <div class="roster-filter">
          <label for="roster-grade-min">最低岗级</label>
          <a-input-number id="roster-grade-min" v-model:value="filters.gradeMin" :precision="0"
            :min="-2147483648" :max="2147483647" />
        </div>
        <div class="roster-filter">
          <label for="roster-grade-max">最高岗级</label>
          <a-input-number id="roster-grade-max" v-model:value="filters.gradeMax" :precision="0"
            :min="-2147483648" :max="2147483647" />
        </div>
        <div class="roster-filter">
          <label for="roster-hired-from">入职起始日</label>
          <a-input id="roster-hired-from" v-model:value="filters.hiredFrom" type="date" />
        </div>
        <div class="roster-filter">
          <label for="roster-hired-to">入职截止日</label>
          <a-input id="roster-hired-to" v-model:value="filters.hiredTo" type="date" />
        </div>
      </div>
      <a-alert v-if="filterError" class="roster-filter-error" :message="filterError" type="error" show-icon role="alert" />
    </form>

    <p v-if="applied.asOf && !loading && !initializing && !listError" class="roster-results" role="status">
      <time :datetime="applied.asOf">{{ applied.asOf }}</time> 的{{ rosterTitle }}
      <span v-if="applied.query"> · “{{ applied.query }}”</span>
      <span> · 共 {{ total }} 条任用</span>
      <span v-if="showingLeft"> · 仅含基准日前已离职的任用，部门、岗位、岗级和品牌项目按各任用最后在职日核对。</span>
    </p>

    <a-table
      :columns="columns"
      :data-source="rows"
      row-key="id"
      :loading="initializing || loading"
      :scroll="{ x: showingLeft ? 1064 : 944 }"
      :pagination="total > pageSize ? { current: page, pageSize, total, showSizeChanger: false, onChange: loadRoster } : false"
    >
      <template #emptyText>
        <span v-if="initializing || loading" role="status">正在读取{{ rosterTitle }}…</span>
        <a-empty v-else :description="listError ? rosterTitle + '读取失败'
          : showingLeft ? '没有匹配的已离职任用' : hasConditions(applied) ? '没有匹配的在职员工' : '所选日期暂无在职员工'" />
      </template>
      <template #bodyCell="{ column, record, text }">
        <div v-if="column.key === 'employee'" class="roster-employee">
          <strong>{{ record.full_name }}</strong>
          <span class="roster-number">{{ record.employee_no }}</span>
        </div>
        <div v-else-if="column.key === 'actions'" class="roster-row-actions">
          <a-button type="link" size="small" :disabled="loading" @click="profileEntry = record">档案</a-button>
          <a-button v-if="showingLeft" type="link" size="small" :disabled="loading"
            @click="rehireFromRoster(record)">再入职</a-button>
          <template v-else>
            <a-button type="link" size="small" :disabled="loading" @click="openEditor('transfer', record)">转岗</a-button>
            <a-button v-if="record.employment_type_code === 'PROBATION'" type="link" size="small"
              :disabled="loading" @click="openEditor('regularize', record)">转正</a-button>
            <a-button type="link" size="small" danger :disabled="loading" @click="openEditor('leave', record)">离职</a-button>
          </template>
        </div>
        <template v-else-if="column.dataIndex === 'employment_type_code'">{{ employmentTypeName(text) }}</template>
        <time v-else-if="column.dataIndex === 'hired_on' || column.dataIndex === 'left_on'"
          :datetime="text" class="roster-number">{{ text }}</time>
        <template v-else>{{ text ?? '—' }}</template>
      </template>
    </a-table>
  </section>

  <a-modal
    :open="mode !== null"
    :title="editor?.title"
    :ok-text="editor?.action"
    :width="600"
    wrap-class-name="business-dialog"
    :mask-closable="false"
    :keyboard="!saving"
    :confirm-loading="saving"
    :cancel-button-props="{ disabled: saving }"
    :ok-button-props="{ disabled: mode === 'rehire' && !former, danger: mode === 'leave' }"
    @ok="save"
    @cancel="closeEditor"
  >
    <a-alert v-if="formError" :message="formError" type="error" show-icon class="form-alert" role="alert" />
    <div v-if="selected" class="roster-context">
      <strong>{{ selected.full_name }}</strong>
      <span class="roster-number">{{ selected.employee_no }}</span>
      <span v-if="selected.department_name">原部门：{{ selected.department_name }}</span>
      <span v-if="selected.position_name">原岗位：{{ selected.position_name }}</span>
    </div>
    <a-form layout="vertical" :colon="false">
      <a-form-item v-if="mode === 'rehire'" html-for="roster-former-number">
        <template #label>原工号 <span class="roster-required" aria-hidden="true">*</span></template>
        <div class="roster-lookup">
          <a-input
            id="roster-former-number"
            name="former-employee-number"
            v-model:value="formerNo"
            aria-label="原工号"
            aria-required="true"
            placeholder="输入离职时的工号"
            autocomplete="off"
            :spellcheck="false"
            :maxlength="128"
            :disabled="saving"
            @press-enter="findFormerEmployment"
          />
          <a-button :loading="lookingUp" :disabled="saving" @click="findFormerEmployment">查找离职记录</a-button>
        </div>
        <a-alert v-if="lookupError" type="error" :message="lookupError" class="roster-error" role="alert" />
        <div v-if="former" class="roster-context">
          <strong>{{ former.full_name }}</strong>
          <span class="roster-number">{{ former.employee_no }}</span>
          <span>最后在职日 {{ former.left_on }}</span>
        </div>
      </a-form-item>
      <template v-if="mode !== 'rehire' || former">
        <div :class="{ 'roster-form-grid': mode === 'hire' }">
          <a-form-item
            v-if="mode === 'hire'"
            html-for="roster-edit-fullName"
            :validate-status="attempted && errors.fullName ? 'error' : undefined"
            :help="attempted && errors.fullName ? errors.fullName : undefined"
          >
            <template #label>姓名 <span class="roster-required" aria-hidden="true">*</span></template>
            <a-input id="roster-edit-fullName" name="employee-name" v-model:value="form.fullName" aria-label="姓名"
              aria-required="true" :aria-invalid="attempted && !!errors.fullName" placeholder="输入员工姓名"
              autocomplete="off" :maxlength="64" :disabled="saving" />
          </a-form-item>
          <a-form-item
            html-for="roster-edit-date"
            :validate-status="attempted && errors.date ? 'error' : undefined"
            :help="attempted && errors.date ? errors.date : undefined"
          >
            <template #label>{{ editor?.date }} <span class="roster-required" aria-hidden="true">*</span></template>
            <a-input id="roster-edit-date" name="effective-date" v-model:value="form.date" type="date"
              :aria-label="editor?.date" aria-required="true" :aria-invalid="attempted && !!errors.date" :disabled="saving" />
          </a-form-item>
        </div>
        <p v-if="mode === 'leave'" class="roster-help">
          该日期是员工最后在职的一天，任职于次日结束。
        </p>
        <p v-else-if="mode === 'regularize'" class="roster-help">转正从生效日起更新用工类型，工号继续沿用。</p>
        <fieldset v-else class="roster-assignment">
          <legend>任职安排</legend>
          <div class="roster-form-grid">
            <a-form-item
              label="部门" html-for="roster-edit-department" required
              :validate-status="attempted && errors.department ? 'error' : undefined"
              :help="attempted && errors.department ? errors.department : undefined"
            >
              <a-select
                id="roster-edit-department"
                :value="form.departmentId"
                aria-label="部门"
                aria-required="true"
                :aria-invalid="attempted && !!errors.department"
                :options="departmentOptions"
                :disabled="saving"
                show-search
                option-filter-prop="label"
                placeholder="从部门档案选择"
                @update:value="selectDepartment"
              />
              <template v-if="!departmentOptions.length" #extra>
                <a-button type="link" class="roster-maintain-link" :disabled="saving" @click="openCatalog()">
                  维护部门与岗位
                </a-button>
              </template>
            </a-form-item>
            <a-form-item
              label="岗位" html-for="roster-edit-position" required
              :validate-status="attempted && errors.position ? 'error' : undefined"
              :help="attempted && errors.position ? errors.position : undefined"
            >
              <a-select
                id="roster-edit-position"
                v-model:value="form.positionId"
                aria-label="岗位"
                aria-required="true"
                :aria-invalid="attempted && !!errors.position"
                :options="positionOptions"
                :disabled="saving || !form.departmentId || !positionOptions.length"
                show-search
                option-filter-prop="label"
                :placeholder="!form.departmentId ? '请先选择部门' : positionOptions.length ? '从本部门选择岗位' : '该部门暂无岗位'"
              />
              <template v-if="form.departmentId && !positionOptions.length" #extra>
                <a-button id="roster-edit-position-maintain" type="link" class="roster-maintain-link" :disabled="saving"
                  @click="openCatalog('positions', form.departmentId)">维护该部门岗位</a-button>
              </template>
            </a-form-item>
          </div>
          <a-form-item
            html-for="roster-edit-employmentType"
            :validate-status="attempted && errors.employmentType ? 'error' : undefined"
            :help="attempted && errors.employmentType ? errors.employmentType : undefined"
          >
            <template #label>用工类型 <span class="roster-required" aria-hidden="true">*</span></template>
            <a-select
              id="roster-edit-employmentType"
              v-model:value="form.employmentType"
              aria-label="用工类型"
              aria-required="true"
              :aria-invalid="attempted && !!errors.employmentType"
              :options="employmentTypeOptions"
              :disabled="saving"
              placeholder="选择用工类型"
            />
          </a-form-item>
          <a-form-item v-if="mode === 'transfer'" label="岗级处理" html-for="roster-edit-grade-change"
            :extra="form.gradeChange === 'keep' ? '沿用转岗生效日原任职的岗级。' : undefined">
            <a-select id="roster-edit-grade-change" v-model:value="form.gradeChange" aria-label="岗级处理"
              :options="gradeChanges" :disabled="saving" />
          </a-form-item>
          <a-form-item v-if="showGradeEntry" label="岗级" html-for="roster-edit-positionGrade" :required="mode === 'transfer'"
            :validate-status="attempted && errors.positionGrade ? 'error' : undefined"
            :help="attempted && errors.positionGrade ? errors.positionGrade : undefined">
            <a-input id="roster-edit-positionGrade" v-model:value="form.positionGrade" aria-label="岗级"
              :aria-required="mode === 'transfer'" :aria-invalid="attempted && !!errors.positionGrade"
              :maxlength="12" :disabled="saving" :placeholder="mode === 'transfer' ? '输入整数' : '输入整数，可留空'" />
          </a-form-item>
          <dl class="roster-number-preview">
            <dt>工号 <span>{{ mode === 'transfer' ? '沿用当前工号' : '保存时自动生成' }}</span></dt>
            <dd aria-live="polite">
              <code v-if="mode === 'transfer'">{{ selected?.employee_no }}</code>
              <template v-else-if="generatedNumberPattern"><code>{{ generatedNumberPattern }}</code><span>保存时分配唯一流水号</span></template>
              <span v-else>选择部门和岗位后显示编号格式</span>
            </dd>
          </dl>
        </fieldset>
        <a-form-item v-if="mode === 'leave' || mode === 'transfer' || mode === 'regularize'"
          :label="mode === 'leave' ? '离职原因' : mode === 'regularize' ? '转正说明' : '转岗原因'" html-for="roster-edit-reason">
          <a-textarea id="roster-edit-reason" v-model:value="form.reason" :rows="2" :disabled="saving" />
        </a-form-item>
      </template>
    </a-form>
  </a-modal>

  <PositionCatalog v-if="options" v-model:open="catalog.open" :initial-tab="catalog.tab"
    :initial-department-id="catalog.departmentId" :departments="options.departments"
    :positions="options.positions" @department-added="addDepartment" @position-added="addPosition" />
  <EmployeeProfileDialog v-if="profileEntry && options" :employee-id="profileEntry.employee_id" :employment-id="profileEntry.id"
    :today="options.today"
    @close="profileEntry = undefined" @changed="loadRoster()" />
</template>

<style scoped>
.roster-heading {
  align-items: flex-end;
  flex-wrap: wrap;
  gap: 16px;
}
.roster-actions,
.roster-row-actions,
.roster-lookup {
  display: flex;
  align-items: center;
  gap: 8px;
}
.roster-actions {
  flex-wrap: wrap;
}
.roster-panel :deep(.ant-table-cell) {
  overflow-wrap: anywhere;
}
.roster-filters {
  display: grid;
  grid-template-columns: minmax(140px, 180px) minmax(110px, 132px) minmax(180px, 300px) auto;
  align-items: end;
  gap: 16px;
  padding: 0 24px 16px;
}
.roster-filter {
  min-width: 0;
}
.roster-advanced {
  grid-column: 1 / -1;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(156px, 100%), 1fr));
  gap: 12px 16px;
  align-items: start;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.roster-filter :deep(.ant-select),
.roster-advanced :deep(.ant-input-number) {
  width: 100%;
}
.roster-filter-help {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 13px;
}
.roster-filter-error {
  grid-column: 1 / -1;
}
.roster-filter label {
  display: block;
  margin-bottom: 8px;
  color: var(--ink);
  font-weight: 500;
}
.roster-results {
  min-width: 0;
  margin: 0;
  padding: 0 24px 12px;
  color: var(--muted);
  font-size: 13px;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}
.roster-employee {
  display: grid;
  gap: 4px;
}
.roster-employee strong {
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
}
.roster-employee .roster-number {
  color: var(--muted);
}
.roster-form-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  column-gap: 16px;
}
.roster-assignment {
  min-width: 0;
  padding: 0;
  margin: 0 0 16px;
  border: 0;
}
.roster-assignment legend {
  margin-bottom: 16px;
  padding: 12px 0 0;
  border-top: 1px solid var(--line);
  color: var(--ink);
  font-size: 15px;
  font-weight: 600;
}
.roster-number-preview {
  margin: 0;
  padding: 12px 16px;
  border-radius: 8px;
  background: var(--canvas);
  overflow-wrap: anywhere;
}
.roster-number-preview dt,
.roster-number-preview dd {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 8px;
  margin: 0;
}
.roster-number-preview dt {
  margin-bottom: 4px;
  color: var(--ink);
  font-weight: 600;
}
.roster-number-preview span {
  color: var(--muted);
  font-size: 13px;
  font-weight: 400;
}
.roster-number-preview code {
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}
.roster-context {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 12px;
  margin-bottom: 16px;
  border: 1px solid var(--line);
  border-radius: 8px;
  color: var(--muted);
  overflow-wrap: anywhere;
}
.roster-context strong {
  color: var(--ink);
}
.roster-lookup + .roster-context,
.roster-error {
  margin-top: 8px;
  margin-bottom: 0;
}
.roster-help {
  margin: -8px 0 16px;
  color: var(--muted);
}
.roster-number {
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.roster-maintain-link {
  padding-inline: 0;
}
.roster-required {
  margin-inline-start: 4px;
  color: var(--muted);
}
@media (max-width: 1040px) {
  .roster-filters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 760px) {
  .roster-filters,
  .roster-form-grid {
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }
  .roster-filters,
  .roster-results {
    padding-inline: 16px;
  }
  .roster-form-grid {
    gap: 0;
  }
}
</style>
