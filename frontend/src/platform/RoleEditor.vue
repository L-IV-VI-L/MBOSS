<script setup lang="ts">
/** 角色配置界面；授权完整替换前显式确认，所有边界由后端事务服务执行。 */
import { computed, reactive, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import type { Authorizations, Delegation, Department, GrantRule, Permission, Role } from '../shared/types'
import { allPages, errorMessage, request } from './api'
import { indexPermissions, menuLabel, readStates, scopes, systemName } from './permissionCatalog'

import RoleMembers from './RoleMembers.vue'
import { drawerTitle as vDrawerTitle } from '../shared/drawerTitle'

const props = defineProps<{ role: Role }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const active = ref(props.role.is_builtin ? 'members' : 'metadata'), loading = ref(false), saving = ref(false), error = ref('')
const loaded = ref(new Set(['metadata', 'members']))
const memberSaving = ref(false)
const locked = computed(() => saving.value || memberSaving.value)
const ready = computed(() => loaded.value.has(active.value))
let generation = 0
const permissions = ref<Permission[]>([]), roles = ref<Role[]>([]), departments = ref<Department[]>([])
const delegations = ref<Delegation[]>([])
type GrantDraft = GrantRule & { rowKey: number; system: string; feature: string; expanded: boolean }
let nextRow = 0
const grants = ref<GrantDraft[]>([]), menus = ref<string[]>([])
const catalog = computed(() => indexPermissions(permissions.value))
const systems = computed(() => Array.from(catalog.value.features.keys()).map(label => ({ value:label, label })))
const menuOptions = computed(() => catalog.value.menus.map(p => ({ value:p.code, label:menuLabel(p) })))
const meta = reactive({ name: props.role.name, description: props.role.description, is_active: props.role.is_active })
const protectedRole = ref(props.role.is_protected), delegationRole = ref<number>()
const canAssign = ref(false), canEdit = ref(false)
const path = `/api/rbac/roles/${props.role.id}/`

// 菜单多选在选择后仍可继续操作，第一次 Escape 只收起选项并保留授权草稿。
const menuOpen = ref(false)
function handleMenuKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && menuOpen.value) {
    event.stopPropagation()
    menuOpen.value = false
  }
}

function scopeOptions(action:string) {
  const permission=catalog.value.byCode.get(action)
  if (!permission) return []
  return permission.allowed_scopes ? scopes.filter(scope=>permission.allowed_scopes!.includes(scope.value)) : scopes
}
function fieldOptions(grant: GrantRule) {
  const resource = catalog.value.byCode.get(grant.action)?.resource
  return resource ? catalog.value.fields.get(resource) ?? [] : []
}
/** 新动作清空旧字段，避免在界面上把跨资源字段带入新的授权项。 */
function resetFields(grant: GrantRule) {
  grant.fields = fieldOptions(grant).map(p => ({ code: p.code, read_state: 'HIDDEN', can_write: false }))
  grant.departments = []; grant.scope = scopeOptions(grant.action)[0]?.value ?? ''
}
function fieldName(code: string) { return catalog.value.byCode.get(code)?.name || '字段名称待核对' }
function draft(rule: GrantRule = { action:'', scope:'', departments:[], fields:[] }): GrantDraft {
  const p = catalog.value.byCode.get(rule.action)
  return { ...rule, rowKey:++nextRow, system:p ? systemName(p.module,p.module_name) : '', feature:p?.resource ?? '', expanded:!p }
}
function chooseFeature(grant: GrantDraft, feature: string) {
  grant.feature = feature
  grant.action = ''
  resetFields(grant)
}
function chooseSystem(grant: GrantDraft, system: string) {
  grant.system = system
  chooseFeature(grant, '')
}
function featureOptions(system: string) {
  return Array.from(catalog.value.features.get(system) ?? [], ([value,label]) => ({ value,label }))
    .sort((a,b) => a.label.localeCompare(b.label,'zh-CN'))
}
function grantTitle(grant: GrantDraft) {
  const p = catalog.value.byCode.get(grant.action)
  return p ? [grant.system,p.resource_name,p.name].join(' / ') : '新增功能授权'
}
const assistantResource = 'assistant.conversation'
const assistantMenu = assistantResource + '.menu.use'
const assistantAvailable = computed(() => permissions.value.some(p => p.code === assistantMenu))
function addAssistantAccess() {
  if (!menus.value.includes(assistantMenu)) menus.value.push(assistantMenu)
  for (const action of ['view', 'ask']) {
    const code = assistantResource + '.action.' + action
    let grant = grants.value.find(g => g.action === code)
    if (!grant) {
      grant = draft({ action: code, scope: 'SELF', departments: [], fields: [] })
      resetFields(grant)
      grants.value.push(grant)
    }
    for (const field of grant.fields) {
      if (action === 'view' && ['title','question','answer','citations'].some(key => field.code === assistantResource + '.field.' + key))
        field.read_state = 'PLAIN'
      if (action === 'ask' && field.code === assistantResource + '.field.question') field.can_write = true
    }
  }
  message.success('本人手册问答已加入草稿，保存全部授权后生效。')
}
async function refreshLinks() {
  delegations.value = await allPages<Delegation>(path + 'delegations/')
}
async function load() {
  const tab = active.value, token = ++generation
  error.value = ''; loading.value = false
  if (loaded.value.has(tab)) return
  loading.value = true
  try {
    if (tab === 'grants') {
      const [permissionList, departmentList, authorization] = await Promise.all([
        allPages<Permission>('/api/rbac/permissions/'), allPages<Department>('/api/org/departments/'),
        request<Authorizations>(path + 'authorizations/'),
      ])
      if (token !== generation) return
      permissions.value = permissionList; departments.value = departmentList
      grants.value = authorization.grants.map(rule => draft(rule)); menus.value = authorization.menus
      for (const grant of grants.value) for (const field of fieldOptions(grant)) {
        if (!grant.fields.some(f => f.code === field.code)) grant.fields.push({ code: field.code, read_state: 'HIDDEN', can_write: false })
      }
    } else {
      const [roleList, relations] = await Promise.all([allPages<Role>('/api/rbac/roles/'), allPages<Delegation>(path + 'delegations/')])
      if (token !== generation) return
      roles.value = roleList; delegations.value = relations
    }
    loaded.value.add(tab)
  } catch (reason) { if (token === generation) error.value = errorMessage(reason) }
  finally { if (token === generation) loading.value = false }
}
/** 一次只提交一项管理事务；失败保留编辑内容，禁止自动重试敏感写入。 */
async function mutate(action: () => Promise<unknown>) {
  if (saving.value || !ready.value) return
  saving.value = true; error.value = ''
  try { await action(); message.success('配置已保存'); emit('saved') }
  catch (reason) { error.value = errorMessage(reason) }
  finally { saving.value = false }
}
async function saveGrants() {
  await mutate(async () => {
    const rules = grants.value.map(({ action, scope, departments, fields }) => ({ action, scope, departments, fields }))
    await request(path + 'authorizations/', 'PUT', { grants: rules, menus: menus.value })
  })
}
async function delegate() {
  if (!delegationRole.value) return
  await mutate(async () => { await request(path + `delegations/${delegationRole.value}/`, 'PUT', { can_assign: canAssign.value, can_edit: canEdit.value }); await refreshLinks() })
}
watch(active, load)
</script>

<template>
  <a-drawer open width="min(800px, 100vw)" :destroy-on-close="true" :mask-closable="false" :closable="!locked" :keyboard="!locked" @close="emit('close')">
    <template #title><span :id="'role-title-'+role.id" v-drawer-title>{{ role.is_builtin ? '管理成员' : '配置角色' }} · {{ role.name }}</span></template>
    <a-alert v-if="error" :message="error" type="error" class="form-alert" show-icon role="alert" />
    <a-spin :spinning="loading">
      <a-button v-if="!ready && !loading" @click="load">重新加载配置</a-button>
      <a-alert v-if="role.is_builtin" type="info" :message="role.description" description="内置岗位仅维护成员。分配前请先在账号管理设置所属部门。" />
      <a-tabs v-model:active-key="active">
        <a-tab-pane v-if="!role.is_builtin" key="metadata" tab="基本信息" :disabled="locked">
          <a-form layout="vertical"><a-form-item label="角色名称"><a-input v-model:value="meta.name" aria-label="配置角色名称" :maxlength="64" /></a-form-item><a-form-item label="说明"><a-input v-model:value="meta.description" aria-label="配置角色说明" :maxlength="255" /></a-form-item><a-form-item label="有效状态"><a-switch v-model:checked="meta.is_active" aria-label="角色有效状态" /></a-form-item><a-button type="primary" :loading="saving" :disabled="!meta.name.trim()" @click="mutate(() => request(path, 'PATCH', meta))">保存基本信息</a-button></a-form>
          <div class="form-divider"></div><h3>保护级别</h3><p class="muted">敏感管理能力必须由受保护角色承载。更改级别需满足已有授权和委派约束。</p><div class="inline-form"><a-checkbox v-model:checked="protectedRole">受保护角色</a-checkbox><a-popconfirm title="确认修改角色保护级别？" @confirm="mutate(() => request(path + 'protection/', 'PUT', { protected: protectedRole }))"><a-button :loading="saving">更新保护级别</a-button></a-popconfirm></div>
        </a-tab-pane>
        <a-tab-pane v-if="!role.is_builtin" key="grants" tab="动作与字段" :disabled="locked"><template v-if="loaded.has('grants')">
          <a-alert message="每项动作独立配置范围及字段。保存将替换此角色的全部动作和菜单授权。" type="info" show-icon class="form-alert" />
          <div v-if="assistantAvailable" class="inline-form">
            <a-button :disabled="saving" @click="addAssistantAccess">添加本地助手授权</a-button>
            <span class="muted">包含本人会话、提问和菜单。手册 AI、通用聊天和维护队列可分别添加动作。</span>
          </div>
          <div v-for="(grant, index) in grants" :key="grant.rowKey" class="grant-card">
            <button type="button" class="grant-summary" :aria-expanded="grant.expanded" @click="grant.expanded=!grant.expanded">
              <strong>{{ grantTitle(grant) }}</strong>
              <span>{{ scopes.find(s => s.value === grant.scope)?.label }} {{ grant.expanded ? '收起' : '展开' }}</span>
            </button>
            <template v-if="grant.expanded">
            <a-form layout="vertical">
              <div class="grant-path">
                <a-form-item label="所属系统" :html-for="`grant-system-${index}`"><a-select :id="`grant-system-${index}`" :value="grant.system || undefined" placeholder="选择系统" :options="systems" @change="chooseSystem(grant,$event)" /></a-form-item>
                <a-form-item label="业务功能" :html-for="`grant-feature-${index}`"><a-select :id="`grant-feature-${index}`" :value="grant.feature || undefined" :disabled="!grant.system" placeholder="选择功能" show-search option-filter-prop="label" :options="featureOptions(grant.system)" @change="chooseFeature(grant,$event)" /></a-form-item>
                <a-form-item label="允许操作" :html-for="`grant-action-${index}`"><a-select :id="`grant-action-${index}`" :value="grant.action ? catalog.byCode.get(grant.action)?.code : undefined" :disabled="!grant.feature" placeholder="选择操作" show-search option-filter-prop="label" :options="(catalog.actions.get(grant.feature) || []).map(p => ({ value:p.code, label:p.name }))" @change="grant.action=$event; resetFields(grant)" /></a-form-item>
              </div>
              <template v-if="grant.action">
              <a-form-item label="数据范围" :html-for="`grant-scope-${index}`"><a-select :id="`grant-scope-${index}`" v-model:value="grant.scope" :options="scopeOptions(grant.action)" @change="grant.departments = []" /></a-form-item>
              <a-form-item v-if="grant.scope === 'CUSTOM'" label="指定部门" :html-for="`grant-departments-${index}`"><a-select :id="`grant-departments-${index}`" v-model:value="grant.departments" mode="multiple" :options="departments.filter(d => d.is_active || grant.departments.includes(d.id)).map(d => ({ value:d.id, label:d.name + (d.is_active ? '' : '（已停用）') }))" /></a-form-item>
              </template>
            </a-form>
            <div v-if="grant.fields.length" class="field-table">
              <div class="field-row field-header"><span>业务字段</span><span>读取方式</span><span>允许写入</span></div>
              <div v-for="field in grant.fields" :key="field.code" class="field-row">
                <span>{{ fieldName(field.code) }}</span>
                <div><label :for="`read-${index}-${field.code}`" class="sr-only">{{ fieldName(field.code) }}读取方式 {{ index + 1 }}</label><a-select :id="`read-${index}-${field.code}`" v-model:value="field.read_state" :options="readStates.map(s => ({...s, disabled:s.value === 'MASKED' && !catalog.byCode.get(field.code)?.has_masker}))" style="width: 100%" /></div>
                <a-checkbox v-if="catalog.byCode.get(grant.action)?.allows_write && catalog.byCode.get(field.code)?.allows_write" v-model:checked="field.can_write"><span class="sr-only">{{ fieldName(field.code) }}允许写入 {{ index + 1 }}</span></a-checkbox><span v-else class="muted">不可写</span>
              </div>
            </div>
            <a-button type="text" danger :disabled="saving" @click="grants.splice(index, 1)">移除此项</a-button>
            </template>
          </div>
          <a-empty v-if="!grants.length" description="当前角色未配置动作授权" />
          <a-button block class="add-grant" :disabled="saving" @click="grants.push(draft())">＋ 添加动作授权</a-button>
          <h3><label for="role-menus">菜单入口</label></h3><a-select id="role-menus" v-model:value="menus" mode="multiple" option-filter-prop="label" :open="menuOpen" @dropdown-visible-change="menuOpen = $event" @input-key-down="handleMenuKey" placeholder="按系统或功能名称搜索" style="width: 100%" :options="menuOptions" />
          <p class="muted">菜单决定成员能看到哪些入口。进入页面后能做什么，由上面的操作、数据范围和字段共同决定。</p>
          <a-popconfirm title="确认完整替换该角色的动作和菜单授权？移除项将立即撤回。" @confirm="saveGrants"><a-button type="primary" :loading="saving" :disabled="grants.some(g => !g.action)">保存全部授权</a-button></a-popconfirm>
        </template></a-tab-pane>
        <a-tab-pane key="members" tab="角色成员" :disabled="locked"><RoleMembers v-if="active === 'members'" :role-id="role.id" @saving="memberSaving = $event" @saved="emit('saved')" /></a-tab-pane>
        <a-tab-pane v-if="!role.is_builtin" key="delegations" tab="管理委派" :disabled="locked"><template v-if="loaded.has('delegations')">
          <p class="muted">允许本角色的成员分配或维护指定的普通角色。委派还需匹配对应的管理动作和字段写权限。</p>
          <a-form layout="vertical"><a-form-item label="目标普通角色" html-for="delegation-role"><a-select id="delegation-role" v-model:value="delegationRole" :options="roles.filter(r => !r.is_protected && !r.is_builtin && r.id !== role.id).map(r => ({ value: r.id, label: r.name }))" /></a-form-item><div class="inline-form"><a-checkbox v-model:checked="canAssign">可分配成员</a-checkbox><a-checkbox v-model:checked="canEdit">可编辑元信息</a-checkbox><a-button type="primary" :disabled="!delegationRole" :loading="saving" @click="delegate">保存委派</a-button></div></a-form>
          <ul class="member-list"><li v-for="delegation in delegations" :key="delegation.target_role_id"><div><strong>{{ roles.find(r => r.id === delegation.target_role_id)?.name || `角色 #${delegation.target_role_id}` }}</strong><div><a-tag v-if="delegation.can_assign">分配成员</a-tag><a-tag v-if="delegation.can_edit">编辑元信息</a-tag></div></div><a-popconfirm title="确认撤回此委派？" @confirm="mutate(async () => { await request(path + `delegations/${delegation.target_role_id}/`, 'PUT', { can_assign: false, can_edit: false }); await refreshLinks() })"><a-button type="link" danger :loading="saving">撤回委派</a-button></a-popconfirm></li></ul><a-empty v-if="!delegations.length" description="暂无管理委派" />
        </template></a-tab-pane>
      </a-tabs>
    </a-spin>
  </a-drawer>
</template>

<style scoped>
.grant-summary { display:flex; justify-content:space-between; align-items:center; gap:12px; width:100%; border:0; background:transparent; color:inherit; font:inherit; text-align:left; cursor:pointer }
.grant-summary span { color:var(--muted); white-space:nowrap; font-size:12px }
.grant-summary[aria-expanded="true"] { margin-bottom:12px }
.grant-path { display:grid; grid-template-columns: minmax(0, .85fr) minmax(0, 1.2fr) minmax(0, 1.15fr); gap:12px }
.grant-path :deep(.ant-form-item) { min-width:0 }
@media (max-width:600px) { .grant-path { grid-template-columns:minmax(0,1fr); gap:0 } }
</style>
