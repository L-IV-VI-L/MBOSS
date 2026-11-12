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
  employment_type_code: string | null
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

const modes = {
  hire: { title: '新增员工', action: '保存并入职', date: '入职日期', success: '员工档案及首次任用已保存。' },
  transfer: { title: '转岗', action: '确认转岗', date: '转岗生效日', success: '转岗已登记。' },
  leave: { title: '离职', action: '确认离职', date: '最后在职日', success: '离职已登记，最后在职日仍计入花名册。' },
  rehire: { title: '再入职', action: '确认再入职', date: '再入职日期', success: '再入职已登记，沿用原员工档案。' },
  regularize: { title: '员工转正', action: '确认转正', date: '转正生效日', success: '转正已登记。' },
}

const columns = [
  { title: '员工 / 工号', key: 'employee', width: 208 },
  { title: '部门', dataIndex: 'department_name', width: 132 },
  { title: '岗位', dataIndex: 'position_name', width: 116 },
  { title: '用工类型', dataIndex: 'employment_type_code', width: 104 },
  { title: '入职日期', dataIndex: 'hired_on', width: 120 },
  { title: '操作', key: 'actions', width: 192, fixed: 'right' as const },
]

const options = ref<PreviewOptions>()
const filters = reactive({ asOf: '', query: '' })
const applied = ref({ asOf: '', query: '' })
const rows = ref<RosterEntry[]>([])
const page = ref(1)
const loading = ref(false)
const initializing = ref(true)
const listError = ref('')
const success = ref('')
const profileEntry = ref<RosterEntry>()
let listRequest = 0

async function loadRoster() {
  if (!applied.value.asOf) return
  const requestId = ++listRequest
  const params = new URLSearchParams({ as_of: applied.value.asOf, q: applied.value.query })
  loading.value = true
  listError.value = ''
  try {
    const data = await request<{ as_of: string; items: RosterEntry[] }>(`/api/preview/roster/?${params}`)
    if (requestId !== listRequest) return
    rows.value = data.items
    applied.value.asOf = data.as_of
    page.value = Math.min(page.value, Math.max(1, Math.ceil(data.items.length / 20)))
  } catch (error) {
    if (requestId !== listRequest) return
    rows.value = []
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
  applied.value = { asOf: filters.asOf, query: filters.query.trim() }
  page.value = 1
  rows.value = []
  return loadRoster()
}

function resetSearch() {
  if (!options.value) return
  filters.asOf = options.value.today
  filters.query = ''
  return search()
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
  reason: '',
})
const catalog = reactive({
  open: false,
  tab: 'departments' as CatalogTab,
  departmentId: undefined as number | undefined,
})
let initialForm = ''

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
})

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
    reason: '',
  })
  initialForm = JSON.stringify(form)
  mode.value = action
}

function closeEditor() {
  if (saving.value) return
  if ((JSON.stringify(form) !== initialForm || formerNo.value.trim()) && !window.confirm('表单尚未保存。确定关闭吗？')) return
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
  return {
    fullName: action === 'hire' && !form.fullName.trim() ? '请输入姓名。' : '',
    date: dateError,
    department: needsAssignment.value && !form.departmentId ? '请选择部门。' : '',
    position: needsAssignment.value && form.departmentId && !positionOptions.value.some(item => item.value === form.positionId)
      ? '请选择该部门的岗位。' : '',
    employmentType: needsAssignment.value && !form.employmentType ? '请选择用工类型。' : '',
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
      <p>按指定日期查询在职员工和当日任职。</p>
    </div>
    <div class="roster-actions">
      <a-button :disabled="!options" @click="openCatalog()">部门与岗位</a-button>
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
      <h2 id="roster-title">在职名单</h2>
      <a-button :disabled="!applied.asOf" :loading="loading" @click="loadRoster()">刷新</a-button>
    </div>

    <form class="roster-filters" @submit.prevent="search">
      <div class="roster-filter">
        <label for="roster-filter-date">在职日期</label>
        <a-input id="roster-filter-date" name="as-of" v-model:value="filters.asOf" type="date" required />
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
      </div>
    </form>

    <p v-if="applied.asOf && !loading && !initializing && !listError" class="roster-results" role="status">
      <time :datetime="applied.asOf">{{ applied.asOf }}</time> 的在职名单
      <span v-if="applied.query"> · “{{ applied.query }}”</span>
      <span> · 显示 {{ rows.length }} 人</span>
    </p>

    <a-table
      :columns="columns"
      :data-source="rows"
      row-key="id"
      :loading="initializing || loading"
      :scroll="{ x: 872 }"
      :pagination="rows.length > 20 ? { current: page, pageSize: 20, showSizeChanger: false, onChange: (value: number) => page = value } : false"
    >
      <template #emptyText>
        <span v-if="initializing || loading" role="status">正在读取在职名单…</span>
        <a-empty v-else :description="listError ? '在职名单读取失败' : applied.query ? '没有匹配的在职员工' : '所选日期暂无在职员工'" />
      </template>
      <template #bodyCell="{ column, record, text }">
        <div v-if="column.key === 'employee'" class="roster-employee">
          <strong>{{ record.full_name }}</strong>
          <span class="roster-number">{{ record.employee_no }}</span>
        </div>
        <div v-else-if="column.key === 'actions'" class="roster-row-actions">
          <a-button type="link" size="small" :disabled="loading" @click="profileEntry = record">档案</a-button>
          <a-button type="link" size="small" :disabled="loading" @click="openEditor('transfer', record)">转岗</a-button>
          <a-button v-if="record.employment_type_code === 'PROBATION'" type="link" size="small"
            :disabled="loading" @click="openEditor('regularize', record)">转正</a-button>
          <a-button type="link" size="small" danger :disabled="loading" @click="openEditor('leave', record)">离职</a-button>
        </div>
        <template v-else-if="column.dataIndex === 'employment_type_code'">{{ employmentTypeName(text) }}</template>
        <time v-else-if="column.dataIndex === 'hired_on'" :datetime="text" class="roster-number">{{ text }}</time>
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
  <EmployeeProfileDialog v-if="profileEntry" :employee-id="profileEntry.employee_id" :employment-id="profileEntry.id"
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
  grid-template-columns: minmax(140px, 180px) minmax(180px, 300px) auto;
  align-items: end;
  gap: 16px;
  padding: 0 24px 16px;
}
.roster-filter {
  min-width: 0;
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
