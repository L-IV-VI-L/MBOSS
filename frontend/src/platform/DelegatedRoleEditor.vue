<script setup lang="ts">
/** 受限详情只提交获准且实际变化的元信息；成员读取独立分页，写后重新查询权限。 */
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { Modal, message } from 'ant-design-vue'
import type { DelegatedMember, DelegatedRole, Page } from '../shared/types'
import { errorMessage, request } from './api'
import { session } from './session'
import { drawerTitle as vDrawerTitle } from '../shared/drawerTitle'

const props = defineProps<{ roleId: number }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const target = ref<DelegatedRole | null>(null), busy = ref(false), saving = ref(false), error = ref('')
const active = ref('metadata')
const form = reactive({ name: '', description: '', is_active: false })
const keys = ['name', 'description', 'is_active'] as const
const visible = computed(() => keys.filter(key => target.value?.[key] !== undefined))
const writable = computed(() => visible.value.filter(key => target.value?.editable_fields.includes(key)))
const dirty = computed(() => writable.value.some(key => form[key] !== target.value?.[key]))
const members = ref<DelegatedMember[]>([]), candidates = ref<DelegatedMember[]>([])
const memberPage = ref(1), candidatePage = ref(1), memberCount = ref(0), candidateCount = ref(0)
const rowsBusy = ref(false)
const selected = ref<number[]>([])
let generation = 0, rowsGeneration = 0, disposed = false
const path = `/api/rbac/delegated-roles/${props.roleId}/`
const writePath = `/api/rbac/roles/${props.roleId}/`
const columns = [{ title: '账号', key: 'identity' }, { title: '状态', key: 'state' }, { title: '操作', key: 'action', width: 130 }]

function label(user: DelegatedMember) { return user.display_name || user.username || `账号 #${user.id}` }
function patchValues(): Partial<typeof form> {
  const result: Partial<typeof form> = {}
  for (const key of writable.value) if (form[key] !== target.value?.[key]) Object.assign(result, { [key]: form[key] })
  return result
}
function clearRows() { rowsGeneration++; rowsBusy.value = false; members.value = []; candidates.value = []; memberCount.value = 0; candidateCount.value = 0 }

/** 请求代次防止旧响应恢复已撤销数据；重新激活页面时保留仍可读写的未保存字段。 */
async function load(preserve = true) {
  const pendingChanges = preserve ? patchValues() : {}
  const current = ++generation
  selected.value = []
  busy.value = true; error.value = ''; target.value = null; clearRows()
  Object.assign(form, { name: '', description: '', is_active: false })
  try {
    const value = await request<DelegatedRole>(path)
    if (current !== generation || disposed) return
    target.value = value
    for (const key of keys) if (value[key] !== undefined) Object.assign(form, { [key]: value[key] })
    for (const key of writable.value) if (key in pendingChanges) Object.assign(form, { [key]: pendingChanges[key] })
    if (active.value !== 'metadata' && !value.can_view_members) active.value = 'metadata'
    if (active.value === 'candidates' && !value.can_assign) active.value = 'members'
    if (active.value !== 'metadata') await loadRows(1)
  } catch (reason) { if (current === generation && !disposed) error.value = errorMessage(reason) }
  finally { if (current === generation && !disposed) busy.value = false }
}

async function loadRows(next = 1) {
  clearRows()
  if (!target.value?.can_view_members || active.value === 'metadata') return
  const current = rowsGeneration, kind = active.value
  rowsBusy.value = true; error.value = ''
  try {
    const data = await request<Page<DelegatedMember>>(`${path}${kind}/?page=${next}&page_size=20`)
    if (disposed || current !== rowsGeneration || active.value !== kind) return
    if (kind === 'members') { members.value = data.results; memberCount.value = data.count; memberPage.value = next }
    else { candidates.value = data.results; candidateCount.value = data.count; candidatePage.value = next }
  } catch (reason) {
    if (current === rowsGeneration && !disposed) { error.value = errorMessage(reason); target.value = null }
  } finally { if (current === rowsGeneration && !disposed) rowsBusy.value = false }
}

async function mutate(action: () => Promise<unknown>, success: string) {
  if (busy.value || saving.value || !target.value) return
  saving.value = true; error.value = ''
  try { await action(); message.success(success); await load(false); emit('saved') }
  catch (reason) {
    // 失败后先收回操作能力，重新读取才能继续，不沿用旧授权提示。
    target.value = null; clearRows(); error.value = errorMessage(reason)
  } finally { saving.value = false }
}
function saveMetadata() {
  const changes = patchValues()
  if (!Object.keys(changes).length) return
  const apply = () => mutate(() => request(writePath, 'PATCH', changes), '角色信息已保存')
  if ('is_active' in changes) Modal.confirm({ title: '确认修改角色状态？', content: '停用会影响该角色成员的访问权限。', onOk: apply })
  else void apply()
}
async function membership(user: DelegatedMember, remove: boolean) {
  if (!target.value?.can_assign) return
  await mutate(() => request(`${writePath}members/${user.id}/`, remove ? 'DELETE' : 'PUT', {}), remove ? '成员已移除' : '成员已添加')
}
async function batchMembers(remove: boolean) {
  if (!target.value?.can_assign || !selected.value.length || selected.value.length > 100) return
  await mutate(() => request(writePath + 'members/batch/', 'POST', {
    user_ids: selected.value, operation: remove ? 'remove' : 'add',
  }), remove ? '所选成员已移除' : '所选成员已添加')
}
const selection = computed(() => target.value?.can_assign ? {
  selectedRowKeys: selected.value,
  preserveSelectedRowKeys: true,
  onChange: (keys: (string | number)[]) => { selected.value = keys.map(Number) },
  getCheckboxProps: () => ({ disabled: saving.value }),
} : undefined)
function confirmDiscard(): Promise<boolean> {
  if (!dirty.value) return Promise.resolve(true)
  return new Promise(resolve => Modal.confirm({ title: '放弃未保存的角色信息？', okText: '放弃修改', cancelText: '继续编辑', onOk: () => resolve(true), onCancel: () => resolve(false) }))
}
async function close() { if (!saving.value && await confirmDiscard()) emit('close') }
async function switchTab(next: string) {
  if (busy.value || saving.value || !await confirmDiscard()) return
  const reset = dirty.value
  selected.value = []
  active.value = next
  if (reset) await load(false)
  else await loadRows(1)
}
function unload(event: BeforeUnloadEvent) { if (dirty.value) { event.preventDefault(); event.returnValue = '' } }
function refresh() { if (!saving.value && !busy.value && document.visibilityState === 'visible') void load() }
onBeforeRouteLeave(async () => {
  // 身份失效、强制改密或菜单撤回必须退出，未保存提示不能阻止安全跳转。
  if (!session.user || session.user.must_change_password || !session.menus.some(menu => menu.code === 'rbac.role.menu.delegated')) return true
  return !saving.value && await confirmDiscard()
})
onMounted(() => { void load(false); window.addEventListener('focus', refresh); window.addEventListener('beforeunload', unload); document.addEventListener('visibilitychange', refresh) })
onUnmounted(() => { disposed = true; generation++; rowsGeneration++; window.removeEventListener('focus', refresh); window.removeEventListener('beforeunload', unload); document.removeEventListener('visibilitychange', refresh) })
</script>

<template>
  <a-drawer open :width="720" :mask-closable="false" :closable="!saving" :keyboard="!saving" @close="close">
    <template #title><span :id="'delegated-title-'+roleId" v-drawer-title>{{ target?.name ?? `角色 #${roleId}` }}</span></template>
    <a-alert v-if="error" :message="error" type="error" show-icon role="alert" class="form-alert" />
    <a-button :loading="busy" :disabled="saving" class="form-alert" @click="load()">重新读取</a-button>
    <a-spin :spinning="busy">
      <a-tabs v-if="target" :active-key="active" @change="switchTab">
        <a-tab-pane key="metadata" tab="角色信息">
          <a-form layout="vertical" :model="form" @finish="saveMetadata">
            <a-form-item v-if="visible.includes('name')" label="角色名称" html-for="delegated-name"><a-input id="delegated-name" v-model:value="form.name" name="role_name" autocomplete="off" :maxlength="64" :disabled="!writable.includes('name') || saving" required /></a-form-item>
            <a-form-item v-if="visible.includes('description')" label="角色说明" html-for="delegated-description"><a-textarea id="delegated-description" v-model:value="form.description" name="role_description" autocomplete="off" :maxlength="255" :disabled="!writable.includes('description') || saving" /></a-form-item>
            <a-form-item v-if="visible.includes('is_active')" label="角色状态"><a-checkbox v-model:checked="form.is_active" :disabled="!writable.includes('is_active') || saving">启用角色</a-checkbox></a-form-item>
            <p v-if="!visible.length" class="muted">当前未获准查看角色信息字段。</p>
            <a-button v-if="writable.length" type="primary" html-type="submit" :loading="saving" :disabled="!dirty">保存角色信息</a-button>
            <p v-else class="muted">当前角色信息仅可查看。</p>
          </a-form>
        </a-tab-pane>
        <a-tab-pane v-if="target.can_view_members" key="members" tab="角色成员">
          <p class="muted">仅显示你获准查看的普通账号，未显示的成员不代表不存在。</p>
          <a-popconfirm v-if="selected.length" :title="`确认移除选中 ${selected.length} 位成员的此角色？`" @confirm="batchMembers(true)">
            <a-button danger :disabled="saving || selected.length > 100">移除所选（{{ selected.length }}）</a-button>
          </a-popconfirm>
          <a-table :columns="columns" :row-selection="selection" :data-source="members" row-key="id" :pagination="false" :loading="rowsBusy" :scroll="{ x: 450 }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'identity'">{{ label(record) }}<div v-if="record.display_name && record.username" class="cell-secondary">{{ record.username }}</div></template>
              <template v-else-if="column.key === 'state'">{{ record.is_active === undefined ? '未授权查看' : record.is_active ? '有效' : '已停用' }}</template>
              <a-popconfirm v-else-if="column.key === 'action' && target.can_assign" :title="`确认移除 ${label(record)} 的角色？`" @confirm="membership(record, true)"><a-button type="link" danger :disabled="saving">移除成员</a-button></a-popconfirm>
            </template>
          </a-table>
          <div class="pagination"><a-pagination :current="memberPage" :total="memberCount" :page-size="20" :show-size-changer="false" @change="loadRows" /></div>
        </a-tab-pane>
        <a-tab-pane v-if="target.can_view_members && target.can_assign" key="candidates" tab="添加成员">
          <p class="muted">仅显示获准查看、有效且尚未加入的普通账号。</p>
          <a-popconfirm v-if="selected.length" :title="`确认给选中 ${selected.length} 个账号分配此角色？`" @confirm="batchMembers(false)">
            <a-button type="primary" :disabled="saving || selected.length > 100">添加所选（{{ selected.length }}）</a-button>
          </a-popconfirm>
          <a-table :columns="columns" :row-selection="selection" :data-source="candidates" row-key="id" :pagination="false" :loading="rowsBusy" :scroll="{ x: 450 }">
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'identity'">{{ label(record) }}<div v-if="record.display_name && record.username" class="cell-secondary">{{ record.username }}</div></template>
              <template v-else-if="column.key === 'state'">{{ record.is_active === undefined ? '未授权查看' : record.is_active ? '有效' : '已停用' }}</template>
              <a-popconfirm v-else-if="column.key === 'action'" :title="`确认给 ${label(record)} 添加该角色？`" @confirm="membership(record, false)"><a-button type="link" :disabled="saving">添加成员</a-button></a-popconfirm>
            </template>
          </a-table>
          <div class="pagination"><a-pagination :current="candidatePage" :total="candidateCount" :page-size="20" :show-size-changer="false" @change="loadRows" /></div>
        </a-tab-pane>
      </a-tabs>
    </a-spin>
  </a-drawer>
</template>
