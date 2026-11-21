<script lang="ts">
export interface CatalogDepartment {
  id: number
  code: string
  name: string
}

export interface CatalogPosition extends CatalogDepartment {
  department_id: number
}

export type CatalogTab = 'departments' | 'positions'
</script>

<script setup lang="ts">
/** 在员工工作区维护部门资料与岗位。 */
import { Switch } from 'ant-design-vue'
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface DepartmentRecord extends CatalogDepartment {
  parent_id: number | null
  sort_order: number
  is_active: boolean
}

const props = defineProps<{
  open: boolean
  initialTab: CatalogTab
  initialDepartmentId?: number
  departments: CatalogDepartment[]
  positions: CatalogPosition[]
}>()
const emit = defineEmits<{
  'update:open': [value: boolean]
  'department-added': [department: CatalogDepartment]
  'position-added': [position: CatalogPosition]
}>()

const tab = ref<CatalogTab>('departments')
const saving = ref(false)
const error = ref('')
const success = ref('')
const departmentAttempted = ref(false)
const positionAttempted = ref(false)
const departmentsPath = '/api/preview/departments/'
const maxSortOrder = 2147483647
const departmentDefaults = { code: '', name: '', parentId: undefined as number | undefined, sortOrder: 0 as number | null, isActive: true }
const departmentForm = reactive({ ...departmentDefaults })
const positionForm = reactive({ departmentId: undefined as number | undefined, code: '', name: '' })
const catalogDepartments = ref<DepartmentRecord[]>([])
const catalogLoading = ref(false)
const catalogError = ref('')
let catalogRequest = 0
const parentOptions = computed(() => catalogDepartments.value.map(item => ({
  value: item.id,
  label: `${item.name}（${item.code}）${item.is_active ? '' : ' · 已停用'}`,
})))
const departmentNames = computed(() => new Map(catalogDepartments.value.map(item => [item.id, item.name])))
const departmentOptions = computed(() => props.departments.map(item => ({
  value: item.id,
  label: item.name,
})))
const positionsForDepartment = computed(() => props.positions.filter(item => item.department_id === positionForm.departmentId))
const departmentErrors = computed(() => ({
  code: /^[A-Za-z0-9_-]{1,64}$/.test(departmentForm.code.trim()) ? '' : '请输入由英文字母、数字、短横线或下划线组成的部门编码。',
  name: departmentForm.name.trim() ? '' : '请输入部门名称。',
  sort: departmentForm.sortOrder != null && Number.isInteger(departmentForm.sortOrder)
    && departmentForm.sortOrder >= 0 && departmentForm.sortOrder <= maxSortOrder ? '' : '请输入 0 至 2,147,483,647 的整数。',
}))
const positionErrors = computed(() => ({
  department: positionForm.departmentId ? '' : '请选择所属部门。',
  code: /^[A-Za-z0-9_-]{1,32}$/.test(positionForm.code.trim()) ? '' : '请输入由英文字母、数字、短横线或下划线组成的岗位编码。',
  name: positionForm.name.trim() ? '' : '请输入岗位名称。',
}))

/** 部门档案含已停用项，任用和岗位选择仍从花名册的有效候选取数。 */
async function loadDepartments() {
  const sequence = ++catalogRequest
  catalogLoading.value = true
  catalogError.value = ''
  try {
    const response = await request<{ departments: DepartmentRecord[] }>(departmentsPath)
    if (props.open && sequence === catalogRequest) catalogDepartments.value = response.departments
  } catch (failure) {
    if (props.open && sequence === catalogRequest) catalogError.value = errorMessage(failure)
  } finally {
    if (sequence === catalogRequest) catalogLoading.value = false
  }
}

watch(() => props.open, open => {
  if (!open) return
  tab.value = props.initialTab
  Object.assign(departmentForm, departmentDefaults)
  Object.assign(positionForm, { departmentId: props.initialDepartmentId, code: '', name: '' })
  error.value = ''
  success.value = ''
  departmentAttempted.value = false
  positionAttempted.value = false
  catalogDepartments.value = []
  void loadDepartments()
})
watch(tab, () => { error.value = ''; success.value = '' })

function close() {
  if (saving.value) return
  const hasUnsavedText = [departmentForm.code, departmentForm.name, positionForm.code, positionForm.name].some(value => value.trim())
  const hasUnsavedDepartment = departmentForm.parentId !== departmentDefaults.parentId
    || departmentForm.sortOrder !== departmentDefaults.sortOrder || departmentForm.isActive !== departmentDefaults.isActive
  if ((hasUnsavedText || hasUnsavedDepartment) && !window.confirm('尚有未保存的部门或岗位资料。确定关闭吗？')) return
  emit('update:open', false)
}

function modalContainer(trigger: HTMLElement) {
  return trigger.closest<HTMLElement>('.ant-modal-content') ?? document.body
}

async function focusInvalid(scope: 'department' | 'position', fields: Record<string, string>) {
  const invalid = Object.entries(fields).find(([, message]) => message)
  if (!invalid) return false
  await nextTick()
  document.getElementById(`catalog-${scope}-${invalid[0]}`)?.focus()
  return true
}

async function saveDepartment() {
  if (saving.value || catalogLoading.value) return
  error.value = ''
  success.value = ''
  departmentAttempted.value = true
  if (await focusInvalid('department', departmentErrors.value)) return
  const code = departmentForm.code.trim()
  const name = departmentForm.name.trim()
  saving.value = true
  try {
    const department = await request<DepartmentRecord>(departmentsPath, 'POST', {
      code, name, parent_id: departmentForm.parentId ?? null, sort_order: departmentForm.sortOrder, is_active: departmentForm.isActive,
    })
    catalogDepartments.value = [...catalogDepartments.value, department].sort((first, second) => first.sort_order - second.sort_order || first.id - second.id)
    if (department.is_active) {
      emit('department-added', department)
      if (!positionForm.code.trim() && !positionForm.name.trim()) positionForm.departmentId = department.id
    }
    Object.assign(departmentForm, departmentDefaults)
    departmentAttempted.value = false
    success.value = '部门已新增：' + department.name
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

async function savePosition() {
  if (saving.value) return
  error.value = ''
  success.value = ''
  positionAttempted.value = true
  if (await focusInvalid('position', positionErrors.value)) return
  const code = positionForm.code.trim()
  const name = positionForm.name.trim()
  saving.value = true
  try {
    const position = await request<CatalogPosition>('/api/preview/positions/', 'POST', {
      department_id: positionForm.departmentId, code, name,
    })
    emit('position-added', position)
    Object.assign(positionForm, { code: '', name: '' })
    positionAttempted.value = false
    success.value = '岗位已新增：' + position.name
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <a-modal :open="open" title="部门与岗位" :width="600" :z-index="1100" :mask-closable="false" wrap-class-name="business-dialog"
    :keyboard="!saving" :closable="!saving" @cancel="close">
    <a-alert v-if="error" class="form-alert" type="error" show-icon role="alert" :message="error" />
    <a-alert v-if="success" class="form-alert" type="success" show-icon role="status" :message="success" />
    <a-tabs v-model:active-key="tab">
      <a-tab-pane key="departments" tab="部门" :disabled="saving && tab !== 'departments'">
        <a-form layout="vertical" :colon="false" :disabled="saving" @submit="saveDepartment">
          <div class="catalog-grid">
            <a-form-item label="部门编码" html-for="catalog-department-code" required extra="用于工号中的部门段。"
              :validate-status="departmentAttempted && departmentErrors.code ? 'error' : undefined"
              :help="departmentAttempted && departmentErrors.code ? departmentErrors.code : undefined">
              <a-input id="catalog-department-code" name="department-code" v-model:value="departmentForm.code" aria-required="true"
                :aria-invalid="departmentAttempted && !!departmentErrors.code" placeholder="例如 GROWTH" :maxlength="64" autocomplete="off" :spellcheck="false" />
            </a-form-item>
            <a-form-item label="部门名称" html-for="catalog-department-name" required
              :validate-status="departmentAttempted && departmentErrors.name ? 'error' : undefined"
              :help="departmentAttempted && departmentErrors.name ? departmentErrors.name : undefined">
              <a-input id="catalog-department-name" name="department-name" v-model:value="departmentForm.name" aria-required="true"
                :aria-invalid="departmentAttempted && !!departmentErrors.name" placeholder="例如 增长部" :maxlength="64" autocomplete="off" />
            </a-form-item>
            <a-form-item label="上级部门" html-for="catalog-department-parent">
              <a-select id="catalog-department-parent" v-model:value="departmentForm.parentId" aria-label="上级部门"
                allow-clear show-search option-filter-prop="label" :options="parentOptions" :loading="catalogLoading" :disabled="saving || catalogLoading"
                placeholder="留空为顶级部门" :get-popup-container="modalContainer" />
            </a-form-item>
            <a-form-item label="排序" html-for="catalog-department-sort" required
              :validate-status="departmentAttempted && departmentErrors.sort ? 'error' : undefined"
              :help="departmentAttempted && departmentErrors.sort ? departmentErrors.sort : undefined">
              <a-input-number id="catalog-department-sort" v-model:value="departmentForm.sortOrder" class="catalog-sort-number"
                :aria-invalid="departmentAttempted && !!departmentErrors.sort" aria-required="true" :min="0" :max="maxSortOrder" :precision="0" />
            </a-form-item>
            <a-form-item label="有效状态" html-for="catalog-department-active">
              <Switch id="catalog-department-active" v-model:checked="departmentForm.isActive" aria-label="部门有效状态" />
            </a-form-item>
          </div>
          <div class="catalog-actions"><a-button type="primary" html-type="submit" :loading="saving" :disabled="catalogLoading">保存部门</a-button></div>
        </a-form>
        <section class="catalog-records" aria-labelledby="catalog-departments-heading">
          <h3 id="catalog-departments-heading">现有部门</h3>
          <p v-if="catalogLoading" class="muted" role="status">正在读取部门…</p>
          <a-alert v-else-if="catalogError" class="form-alert" type="error" show-icon :message="catalogError">
            <template #action><a-button size="small" :disabled="saving" @click="loadDepartments">重试</a-button></template>
          </a-alert>
          <p v-else-if="!catalogDepartments.length" class="muted">暂无部门。</p>
          <ul v-else>
            <li v-for="department in catalogDepartments" :key="department.id">
              <div>
                <div>{{ department.name }} <code>{{ department.code }}</code></div>
                <small class="muted">{{ department.parent_id == null ? '顶级部门' : departmentNames.get(department.parent_id) }} · 排序 {{ department.sort_order }}</small>
              </div>
              <a-tag :color="department.is_active ? 'success' : undefined">{{ department.is_active ? '有效' : '已停用' }}</a-tag>
            </li>
          </ul>
        </section>
      </a-tab-pane>
      <a-tab-pane key="positions" tab="岗位" :disabled="saving && tab !== 'positions'">
        <a-alert v-if="!departments.length" class="form-alert" type="info" show-icon message="请先在部门标签页新增部门。" />
        <a-form layout="vertical" :colon="false" :disabled="saving || !departments.length" @submit="savePosition">
          <a-form-item label="所属部门" html-for="catalog-position-department" required
            :validate-status="positionAttempted && positionErrors.department ? 'error' : undefined"
            :help="positionAttempted && positionErrors.department ? positionErrors.department : undefined">
            <a-select id="catalog-position-department" v-model:value="positionForm.departmentId" aria-label="所属部门"
              aria-required="true" :options="departmentOptions" show-search option-filter-prop="label"
              :aria-invalid="positionAttempted && !!positionErrors.department" placeholder="从部门档案选择" :get-popup-container="modalContainer" />
          </a-form-item>
          <div class="catalog-grid">
            <a-form-item label="岗位编码" html-for="catalog-position-code" required extra="用于工号中的岗位段。"
              :validate-status="positionAttempted && positionErrors.code ? 'error' : undefined"
              :help="positionAttempted && positionErrors.code ? positionErrors.code : undefined">
              <a-input id="catalog-position-code" name="position-code" v-model:value="positionForm.code" aria-required="true"
                :aria-invalid="positionAttempted && !!positionErrors.code" placeholder="例如 CONTROL" :maxlength="32" autocomplete="off" :spellcheck="false" />
            </a-form-item>
            <a-form-item label="岗位名称" html-for="catalog-position-name" required
              :validate-status="positionAttempted && positionErrors.name ? 'error' : undefined"
              :help="positionAttempted && positionErrors.name ? positionErrors.name : undefined">
              <a-input id="catalog-position-name" name="position-name" v-model:value="positionForm.name" aria-required="true"
                :aria-invalid="positionAttempted && !!positionErrors.name" placeholder="例如 场控" :maxlength="64" autocomplete="off" />
            </a-form-item>
          </div>
          <div class="catalog-actions"><a-button type="primary" html-type="submit" :loading="saving" :disabled="!departments.length">保存岗位</a-button></div>
        </a-form>
        <section v-if="positionForm.departmentId" class="catalog-records" aria-labelledby="catalog-positions-heading">
          <h3 id="catalog-positions-heading">该部门的岗位</h3>
          <p v-if="!positionsForDepartment.length" class="muted">该部门暂无岗位。</p>
          <ul v-else>
            <li v-for="position in positionsForDepartment" :key="position.id">
              <span>{{ position.name }}</span><code>{{ position.code }}</code>
            </li>
          </ul>
        </section>
      </a-tab-pane>
    </a-tabs>
    <template #footer><a-button :disabled="saving" @click="close">关闭</a-button></template>
  </a-modal>
</template>

<style scoped>
.catalog-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 16px;
}
.catalog-sort-number { width: 100%; }
.catalog-actions {
  display: flex;
  justify-content: flex-end;
}
.catalog-records {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.catalog-records h3 {
  font-size: 15px;
  font-weight: 600;
}
.catalog-records ul {
  margin: 0;
  padding: 0;
  max-height: 180px;
  overflow-y: auto;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.catalog-records li {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 12px;
  padding: 8px 12px;
  overflow-wrap: anywhere;
}
.catalog-records li + li {
  border-top: 1px solid var(--line);
}
.catalog-records code {
  color: var(--muted);
  word-break: break-word;
}
@media (max-width: 560px) {
  .catalog-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
