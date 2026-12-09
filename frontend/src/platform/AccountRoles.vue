<script setup lang="ts">
/** 单账号可绑定多个系统角色。跨系统角色作为整体提交，避免拆分原授权。 */
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, errorMessage, request } from './api'
import { systems } from './resourceMenus'
import type { Account, Department, Permission } from '../shared/types'
import RolePermissionPreview, { type PreviewCatalog } from './RolePermissionPreview.vue'
import { indexPermissions, systemName } from './permissionCatalog'

interface AccessRole { id: number; name: string; code: string; modules: string[]; assigned: boolean; managed: boolean; is_active: boolean }
interface RoleSet { roles: AccessRole[]; role_ids: number[] }
const props = defineProps<{ account: Account }>()
const emit = defineEmits<{ close: [] }>()
const roles = ref<AccessRole[]>([])
const baseline = ref<number[]>([])
const selected = ref<number[]>([])
const filter = ref('all'), error = ref(''), busy = ref(false), saving = ref(false), ready = ref(false)
const path = `/api/rbac/accounts/${props.account.id}/roles/`
const expanded = ref<number>()
let previewCatalog: Promise<PreviewCatalog> | undefined
// 只在经办人展开明细时读取控制面目录，本次弹窗内的角色共用中文名称。
function readCatalog() {
  previewCatalog ??= Promise.all([allPages<Permission>('/api/rbac/permissions/'),allPages<Department>('/api/org/departments/')])
    .then(([rows,departments]) => ({ catalog:indexPermissions(rows),departments }))
    .catch(reason => { previewCatalog = undefined; throw reason })
  return previewCatalog
}
const choices = computed(() => roles.value.filter(role => filter.value === 'all' || role.modules.some(module => systemName(module) === filter.value)))
const changed = computed(() => baseline.value.length !== selected.value.length || baseline.value.some(id => !selected.value.includes(id)))
async function load() {
  error.value = ''; busy.value = true; ready.value = false
  try {
    const data = await request<RoleSet>(path)
    roles.value = data.roles; baseline.value = [...data.role_ids]; selected.value = [...data.role_ids]; ready.value = true
  } catch (reason) { error.value = errorMessage(reason) } finally { busy.value = false }
}
async function save() {
  if (!ready.value || saving.value || !changed.value) return
  saving.value = true; error.value = ''
  try {
    await request(path, 'PUT', { role_ids: selected.value, expected_role_ids: baseline.value })
    message.success('账号角色已更新'); emit('close')
  } catch (reason) { error.value = errorMessage(reason) }
  finally { saving.value = false }
}
function toggle(id: number, checked: boolean) {
  selected.value = checked ? [...selected.value, id] : selected.value.filter(value => value !== id)
}
onMounted(load)
</script>

<template>
  <a-modal :open="true" :title="'分配系统角色 · ' + (account.display_name || account.username)" :width="660"
    :mask-closable="false" :closable="false" :keyboard="false">
    <div class="table-toolbar"><label for="role-module">系统筛选</label><a-select id="role-module" v-model:value="filter" style="min-width:150px"
      :options="[{ value:'all', label:'全部系统' }, ...systems.map(area => ({ value:area.name, label:area.name })), { value:'使用助手', label:'使用助手' }]" /></div>
    <a-alert v-if="error" type="error" :message="error" show-icon /><a-button v-if="error" @click="load">重新读取角色</a-button>
    <a-spin :spinning="busy"><div v-if="ready">
      <div v-for="role in choices" :key="role.id">
        <div class="role-row">
        <a-checkbox :checked="role.managed ? role.assigned : selected.includes(role.id)" :disabled="saving || role.managed || (!role.is_active && !selected.includes(role.id))" @change="toggle(role.id, $event.target.checked)">
          {{ role.name }}</a-checkbox>
        <small>{{ [...new Set(role.modules.map(code => systemName(code)))].join(' / ') || '尚未配置业务授权' }}{{ role.managed ? ' · 系统管理' : '' }}{{ role.is_active ? '' : ' · 已停用' }}</small>
        <a-button type="link" size="small" :aria-expanded="expanded === role.id" @click="expanded = expanded === role.id ? undefined : role.id">{{ expanded === role.id ? '收起权限' : '查看权限' }}</a-button>
        </div>
        <RolePermissionPreview v-if="expanded === role.id" :role-id="role.id" :read-catalog="readCatalog" />
      </div><p v-if="!choices.length" class="muted">当前筛选下没有角色。</p>
    </div></a-spin>
    <template #footer>
      <a-popconfirm v-if="changed" title="放弃本次角色变更？" @confirm="emit('close')"><a-button :disabled="saving">取消</a-button></a-popconfirm>
      <a-button v-else :disabled="saving" @click="emit('close')">关闭</a-button>
      <a-popconfirm title="按当前选择更新此账号的完整角色分配？" :disabled="!changed || !ready" @confirm="save"><a-button type="primary" :loading="saving" :disabled="!changed || !ready">保存角色</a-button></a-popconfirm>
    </template>
  </a-modal>
</template>
<style scoped>
.role-row { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto; gap:8px; align-items:center; padding:12px 0; border-bottom:1px solid var(--line); overflow-wrap:anywhere }
.role-row small { color:var(--muted) }
@media (max-width:600px) {
  .role-row { grid-template-columns:minmax(0,1fr) auto }
  .role-row small { grid-column:1; grid-row:2 }
  .role-row button { grid-column:2; grid-row:1 / 3 }
}
</style>
