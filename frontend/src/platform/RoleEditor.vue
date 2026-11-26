<script setup lang="ts">
/** 角色配置界面；授权完整替换前显式确认，所有边界由后端事务服务执行。 */
import { onMounted, reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Account, Authorizations, Delegation, Department, GrantRule, Identity, Permission, Role } from '../shared/types'
import { allPages, errorMessage, request } from './api'

const props = defineProps<{ role: Role }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const active = ref('metadata'), loading = ref(true), saving = ref(false), ready = ref(false), error = ref('')
const permissions = ref<Permission[]>([]), roles = ref<Role[]>([]), departments = ref<Department[]>([]), accounts = ref<Account[]>([])
const members = ref<Identity[]>([]), delegations = ref<Delegation[]>([])
const grants = ref<GrantRule[]>([]), menus = ref<string[]>([])
const meta = reactive({ name: props.role.name, description: props.role.description, is_active: props.role.is_active })
const protectedRole = ref(props.role.is_protected), memberId = ref<number>(), delegationRole = ref<number>()
const canAssign = ref(false), canEdit = ref(false)
const scopes = [{ value: 'ALL', label: '全部记录' }, { value: 'SELF', label: '本人' }, { value: 'DEPT', label: '本部门' }, { value: 'DEPT_AND_CHILD', label: '本部门及下级' }, { value: 'CUSTOM', label: '指定部门' }]
const readStates = [{ value: 'HIDDEN', label: '隐藏' }, { value: 'MASKED', label: '脱敏' }, { value: 'PLAIN', label: '明文' }]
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
  const permission=permissions.value.find(p=>p.code===action)
  if (!permission) return []
  return permission.allowed_scopes ? scopes.filter(scope=>permission.allowed_scopes!.includes(scope.value)) : scopes
}
function fieldOptions(grant: GrantRule) {
  const resource = permissions.value.find(p => p.code === grant.action)?.resource
  return permissions.value.filter(p => p.kind === 'FIELD' && p.resource === resource)
}
/** 新动作清空旧字段，避免在界面上把跨资源字段带入新的授权项。 */
function resetFields(grant: GrantRule) {
  grant.fields = fieldOptions(grant).map(p => ({ code: p.code, read_state: 'HIDDEN', can_write: false }))
  grant.departments = []; grant.scope = scopeOptions(grant.action)[0]?.value ?? ''
}
function fieldName(code: string) { return permissions.value.find(p => p.code === code)?.name || code }
async function refreshLinks() {
  [members.value, delegations.value] = await Promise.all([allPages<Identity>(path + 'members/'), allPages<Delegation>(path + 'delegations/')])
}
async function load() {
  ready.value = false; loading.value = true; error.value = ''
  try {
    const [catalog, roleList, departmentList, accountList, authorization] = await Promise.all([
      allPages<Permission>('/api/rbac/permissions/'), allPages<Role>('/api/rbac/roles/'), allPages<Department>('/api/org/departments/'), allPages<Account>('/api/core/accounts/'), request<Authorizations>(path + 'authorizations/'),
    ])
    permissions.value = catalog; roles.value = roleList; departments.value = departmentList; accounts.value = accountList
    grants.value = authorization.grants; menus.value = authorization.menus
    // 补齐未配置字段为隐藏/不可写，只补当前资源已有目录，不生成新的授权语义。
    for (const grant of grants.value) for (const field of fieldOptions(grant)) {
      if (!grant.fields.some(f => f.code === field.code)) grant.fields.push({ code: field.code, read_state: 'HIDDEN', can_write: false })
    }
    await refreshLinks(); ready.value = true
  } catch (reason) { error.value = errorMessage(reason) }
  finally { loading.value = false }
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
    await request(path + 'authorizations/', 'PUT', { grants: grants.value, menus: menus.value })
  })
}
async function assign() {
  if (!memberId.value) return
  await mutate(async () => { await request(path + `members/${memberId.value}/`, 'PUT', {}); memberId.value = undefined; await refreshLinks() })
}
async function delegate() {
  if (!delegationRole.value) return
  await mutate(async () => { await request(path + `delegations/${delegationRole.value}/`, 'PUT', { can_assign: canAssign.value, can_edit: canEdit.value }); await refreshLinks() })
}
onMounted(load)
</script>

<template>
  <a-drawer open :title="`配置角色 · ${role.name}`" :width="840" :destroy-on-close="true" :mask-closable="false" @close="emit('close')">
    <a-alert v-if="error" :message="error" type="error" class="form-alert" show-icon role="alert" />
    <a-spin :spinning="loading">
      <a-button v-if="!ready && !loading" @click="load">重新加载配置</a-button>
      <a-tabs v-if="ready" v-model:active-key="active">
        <a-tab-pane key="metadata" tab="基本信息">
          <a-form layout="vertical"><a-form-item label="角色名称"><a-input v-model:value="meta.name" aria-label="配置角色名称" :maxlength="64" /></a-form-item><a-form-item label="说明"><a-input v-model:value="meta.description" aria-label="配置角色说明" :maxlength="255" /></a-form-item><a-form-item label="有效状态"><a-switch v-model:checked="meta.is_active" aria-label="角色有效状态" /></a-form-item><a-button type="primary" :loading="saving" :disabled="!meta.name.trim()" @click="mutate(() => request(path, 'PATCH', meta))">保存基本信息</a-button></a-form>
          <div class="form-divider"></div><h3>保护级别</h3><p class="muted">敏感管理能力必须由受保护角色承载。更改级别需满足已有授权和委派约束。</p><div class="inline-form"><a-checkbox v-model:checked="protectedRole">受保护角色</a-checkbox><a-popconfirm title="确认修改角色保护级别？" @confirm="mutate(() => request(path + 'protection/', 'PUT', { protected: protectedRole }))"><a-button :loading="saving">更新保护级别</a-button></a-popconfirm></div>
        </a-tab-pane>
        <a-tab-pane key="grants" tab="动作与字段">
          <a-alert message="每项动作独立配置范围及字段。保存将替换此角色的全部动作和菜单授权。" type="info" show-icon class="form-alert" />
          <div v-for="(grant, index) in grants" :key="index" class="grant-card">
            <div class="section-heading"><h3>授权 {{ index + 1 }}</h3><a-button type="text" danger :disabled="saving" @click="grants.splice(index, 1)">移除此项</a-button></div>
            <a-form layout="vertical">
              <a-form-item :label="`授权动作 ${index + 1}`" :html-for="`grant-action-${index}`"><a-select :id="`grant-action-${index}`" v-model:value="grant.action" show-search option-filter-prop="label" :options="permissions.filter(p => p.kind === 'ACTION').map(p => ({ value: p.code, label: `${p.name} · ${p.resource}` }))" @change="resetFields(grant)" /></a-form-item>
              <a-form-item :label="`数据范围 ${index + 1}`" :html-for="`grant-scope-${index}`"><a-select :id="`grant-scope-${index}`" v-model:value="grant.scope" :options="scopeOptions(grant.action)" @change="grant.departments = []" /></a-form-item>
              <a-form-item v-if="grant.scope === 'CUSTOM'" :label="`指定部门 ${index + 1}`" :html-for="`grant-departments-${index}`"><a-select :id="`grant-departments-${index}`" v-model:value="grant.departments" mode="multiple" :options="departments.filter(d => d.is_active).map(d => ({ value: d.id, label: d.name }))" /></a-form-item>
            </a-form>
            <div v-if="grant.fields.length" class="field-table"><div class="field-row field-header"><span>字段</span><span>读取方式</span><span>允许写入</span></div><div v-for="field in grant.fields" :key="field.code" class="field-row"><span>{{ fieldName(field.code) }}</span><div><label :for="`read-${index}-${field.code}`" class="sr-only">{{ fieldName(field.code) }}读取方式 {{ index + 1 }}</label><a-select :id="`read-${index}-${field.code}`" v-model:value="field.read_state" :options="readStates" style="width: 100%" /></div><a-checkbox v-model:checked="field.can_write"><span class="sr-only">{{ fieldName(field.code) }}允许写入 {{ index + 1 }}</span></a-checkbox></div></div>
          </div>
          <a-empty v-if="!grants.length" description="当前角色未配置动作授权" />
          <a-button block class="add-grant" :disabled="saving" @click="grants.push({ action: '', scope: 'ALL', departments: [], fields: [] })">＋ 添加动作授权</a-button>
          <h3><label for="role-menus">菜单入口</label></h3><a-select id="role-menus" v-model:value="menus" mode="multiple" :open="menuOpen" @dropdown-visible-change="menuOpen = $event" @input-key-down="handleMenuKey" placeholder="选择需要显示的菜单" style="width: 100%" :options="permissions.filter(p => p.kind === 'MENU').map(p => ({ value: p.code, label: p.name }))" />
          <p class="muted">菜单只控制入口显示，不附带动作权限。当前角色管理资源仅支持“全部记录”。</p>
          <a-popconfirm title="确认完整替换该角色的动作和菜单授权？移除项将立即撤回。" @confirm="saveGrants"><a-button type="primary" :loading="saving" :disabled="grants.some(g => !g.action)">保存全部授权</a-button></a-popconfirm>
        </a-tab-pane>
        <a-tab-pane key="members" tab="角色成员">
          <p class="muted">添加和移除成员立即生效。账号状态与受保护关系仍需通过服务校验。</p>
          <div class="inline-form"><label for="role-member" class="sr-only">选择账号</label><a-select id="role-member" v-model:value="memberId" show-search option-filter-prop="label" placeholder="选择账号" :options="accounts.filter(a => !members.some(m => m.id === a.id)).map(a => ({ value: a.id, label: `${a.display_name || a.username} (${a.username})` }))" style="flex: 1" /><a-button type="primary" :disabled="!memberId" :loading="saving" @click="assign">添加成员</a-button></div>
          <ul class="member-list"><li v-for="member in members" :key="member.id"><div><strong>{{ member.display_name || member.username }}</strong><div class="cell-secondary">{{ member.username }}</div></div><a-popconfirm title="确认移除此角色关联？" @confirm="mutate(async () => { await request(path + `members/${member.id}/`, 'DELETE', {}); await refreshLinks() })"><a-button type="link" danger :loading="saving">移除成员</a-button></a-popconfirm></li></ul><a-empty v-if="!members.length" description="暂无角色成员" />
        </a-tab-pane>
        <a-tab-pane key="delegations" tab="管理委派">
          <p class="muted">允许本角色的成员分配或维护指定的普通角色。委派还需匹配对应的管理动作和字段写权限。</p>
          <a-form layout="vertical"><a-form-item label="目标普通角色" html-for="delegation-role"><a-select id="delegation-role" v-model:value="delegationRole" :options="roles.filter(r => !r.is_protected && !r.is_builtin && r.id !== role.id).map(r => ({ value: r.id, label: r.name }))" /></a-form-item><div class="inline-form"><a-checkbox v-model:checked="canAssign">可分配成员</a-checkbox><a-checkbox v-model:checked="canEdit">可编辑元信息</a-checkbox><a-button type="primary" :disabled="!delegationRole" :loading="saving" @click="delegate">保存委派</a-button></div></a-form>
          <ul class="member-list"><li v-for="delegation in delegations" :key="delegation.target_role_id"><div><strong>{{ roles.find(r => r.id === delegation.target_role_id)?.name || `角色 #${delegation.target_role_id}` }}</strong><div><a-tag v-if="delegation.can_assign">分配成员</a-tag><a-tag v-if="delegation.can_edit">编辑元信息</a-tag></div></div><a-popconfirm title="确认撤回此委派？" @confirm="mutate(async () => { await request(path + `delegations/${delegation.target_role_id}/`, 'PUT', { can_assign: false, can_edit: false }); await refreshLinks() })"><a-button type="link" danger :loading="saving">撤回委派</a-button></a-popconfirm></li></ul><a-empty v-if="!delegations.length" description="暂无管理委派" />
        </a-tab-pane>
      </a-tabs>
    </a-spin>
  </a-drawer>
</template>
