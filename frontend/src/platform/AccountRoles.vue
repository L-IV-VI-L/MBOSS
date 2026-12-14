<script setup lang="ts">
/** 单账号可绑定多个系统角色。跨系统角色作为整体提交，避免拆分原授权。 */
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, errorMessage, request } from './api'
import { systems } from './resourceMenus'
import type { Account, Department, Permission } from '../shared/types'
import RolePermissionPreview, { type PreviewCatalog } from './RolePermissionPreview.vue'
import { indexPermissions, systemName } from './permissionCatalog'

interface AccessRole { id: number; name: string; code: string; modules: string[]; assigned: boolean; preset?: 'job' | 'special' | 'system'; primary_module?: string; description?:string; managed: boolean; is_active: boolean }
interface RoleSet { roles: AccessRole[]; role_ids: number[]; department_name: string | null; department_id: number | null }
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
const choices = computed(() => roles.value.filter(role => filter.value === 'all' ||
  (role.primary_module ? [role.primary_module] : role.modules).some(module => systemName(module) === filter.value)))
const department = ref<string | null>(null)
const departmentId = ref<number | null>(null)
const groups = computed(() => [
  {key:'system', name:'系统全功能'},
  {key:'job', name:'常用岗位'}, {key:'special', name:'专项授权'}, {key:'other', name:'其他角色'},
].map(group => ({...group, rows:choices.value.filter(role=>(role.preset || 'other') === group.key)}))
  .filter(group => group.rows.length))
const picked = computed(() => roles.value.filter(role=>selected.value.includes(role.id)))
const addsSystem = computed(() => picked.value.some(role => role.preset === 'system' && !baseline.value.includes(role.id)))
const removed = computed(() => roles.value.filter(role=>baseline.value.includes(role.id) && !selected.value.includes(role.id)))
const changed = computed(() => baseline.value.length !== selected.value.length || baseline.value.some(id => !selected.value.includes(id)))
async function load() {
  error.value = ''; busy.value = true; ready.value = false
  try {
    const data = await request<RoleSet>(path)
    department.value = data.department_name
    departmentId.value = data.department_id
    roles.value = data.roles; baseline.value = [...data.role_ids]; selected.value = [...data.role_ids]; ready.value = true
  } catch (reason) { error.value = errorMessage(reason) } finally { busy.value = false }
}
async function save() {
  if (!ready.value || saving.value || !changed.value) return
  saving.value = true; error.value = ''
  try {
    await request(path, 'PUT', {
      role_ids: selected.value, expected_role_ids: baseline.value, expected_department_id: departmentId.value,
    })
    message.success(picked.value.some(role=>['job_control','job_host'].includes(role.code))
      ? '角色已保存，请在员工花名册核对本人账号绑定' : '账号角色已更新')
    emit('close')
  } catch (reason) { error.value = errorMessage(reason) }
  finally { saving.value = false }
}
function toggle(id: number, checked: boolean) {
  selected.value = checked ? [...selected.value, id] : selected.value.filter(value => value !== id)
}
onMounted(load)
</script>

<template>
  <a-modal :open="true" :title="'分配系统角色 · ' + (account.display_name || account.username)" :width="920" :centered="true"
    :mask-closable="false" :closable="false" :keyboard="false">
    <div class="role-filter"><label for="role-module">系统筛选</label><a-select id="role-module" v-model:value="filter" style="min-width:150px"
      :options="[{ value:'all', label:'全部系统' }, ...systems.map(area => ({ value:area.name, label:area.name })), { value:'使用助手', label:'使用助手' }]" /></div>
    <a-alert v-if="error" type="error" :message="error" show-icon /><a-button v-if="error" @click="load">重新读取角色</a-button>
    <a-spin :spinning="busy"><div v-if="ready" class="assignment">
      <div class="role-list">
        <section v-for="group in groups" :key="group.key" :aria-label="group.name">
          <h3 :class="{special:group.key==='special'}">{{ group.name }} <span>{{ group.rows.length }}</span>
            <span v-if="group.key==='system'" class="scope-note">全公司 · 可多选</span>
          </h3>
      <div v-for="role in group.rows" :key="role.id">
        <div class="role-row">
        <a-checkbox :checked="role.managed ? role.assigned : selected.includes(role.id)" :disabled="saving || role.managed || ((!role.is_active || !account.is_active || (!!role.preset && !department)) && !baseline.includes(role.id))" @change="toggle(role.id, $event.target.checked)">
          {{ role.name }}</a-checkbox>
        <small v-if="role.description">{{ role.description }}</small>
        <small v-else>{{ [...new Set(role.modules.map(code => systemName(code)))].join(' / ') || '尚未配置业务授权' }}{{ role.managed ? ' · 系统管理' : '' }}{{ role.is_active ? '' : ' · 已停用' }}</small>
        <a-button type="link" size="small" :aria-expanded="expanded === role.id" @click="expanded = expanded === role.id ? undefined : role.id">{{ expanded === role.id ? '收起权限' : '查看权限' }}</a-button>
        </div>
        <RolePermissionPreview v-if="expanded === role.id" :role-id="role.id" :read-catalog="readCatalog" />
      </div>
        </section>
        <p v-if="!choices.length" class="muted">当前筛选下没有角色。</p>
      </div>
      <aside aria-label="分配清单" class="selection">
        <h3>{{ account.display_name || account.username }}</h3>
        <small v-if="account.display_name && account.username !== account.display_name">{{ account.username }}</small>
        <p>{{ department || '缺少有效所属部门' }}</p>
        <a-alert v-if="!department" type="warning" message="内置角色暂不生效。请核对账号所属部门及上级部门是否有效。" />
        <h3>已选角色 · {{ picked.length }}</h3>
        <p v-if="!picked.length" class="muted">尚未选择角色</p>
        <div v-for="role in picked" :key="role.id" class="picked">
          <span>{{ role.name }}</span><a-tag v-if="!baseline.includes(role.id)" color="blue">新增</a-tag>
        </div>
        <div v-for="role in removed" :key="role.id" class="picked">
          <span>{{ role.name }}</span><a-tag color="red">移除</a-tag>
        </div>
        <p v-if="picked.some(r=>r.preset==='system')" class="special">可查看全公司在所选系统的敏感数据并办理业务，不含平台管理权限。</p>
        <p v-if="picked.some(r=>r.preset==='special')" class="special">专项角色涉及薪资或收付，保存前请核对经办范围。</p>
        <p v-if="picked.some(r=>['job_control','job_host'].includes(r.code))">查本人班次需在员工花名册绑定本人账号，再关联直播间成员。</p>
        <small>切换系统筛选会保留已选角色。</small>
      </aside>
    </div></a-spin>
    <template #footer>
      <a-popconfirm v-if="changed" title="放弃本次角色变更？" @confirm="emit('close')"><a-button :disabled="saving">取消</a-button></a-popconfirm>
      <a-button v-else :disabled="saving" @click="emit('close')">关闭</a-button>
      <a-popconfirm :title="addsSystem ? '确认授予所选系统全公司的查看和办理权限，并保存角色分配？' : '按当前选择更新此账号的完整角色分配？'" :disabled="!changed || !ready" @confirm="save"><a-button type="primary" :loading="saving" :disabled="!changed || !ready">保存角色</a-button></a-popconfirm>
    </template>
  </a-modal>
</template>
<style scoped>
.role-filter { display:flex; align-items:center; gap:12px }
.assignment { display:grid; grid-template-columns:minmax(0,1fr) 230px; gap:18px; margin-top:14px }
.role-list,.selection { max-height:min(60vh,590px); overflow:auto; scrollbar-gutter:stable }
.role-list { padding-right:8px }
.assignment h3 { font-size:14px; margin:0; font-weight:600 }
.role-list h3 { padding:9px 12px; background:var(--surface-muted,#f4f7fb); border-radius:8px }
.role-list h3 span,.selection small { color:var(--muted); font-weight:400 }
.role-list section+section { margin-top:14px }
.selection { background:var(--surface-muted,#f4f7fb); padding:16px; border-radius:12px; overflow-wrap:anywhere }
.selection p { margin:6px 0 15px; font-size:13px }
.selection h3:not(:first-child) { border-top:1px solid var(--line); padding-top:14px; margin:12px 0 }
.picked { display:flex; justify-content:space-between; align-items:center; margin-bottom:9px }
.special { color:var(--warning,#975100) }
.role-list h3 .scope-note { float:right; color:var(--warning,#975100); font-size:13px }
.role-row { display:grid; grid-template-columns:148px minmax(0,1fr) auto; gap:10px; align-items:center; padding:12px 0; border-bottom:1px solid var(--line); overflow-wrap:anywhere }
.role-row small { color:var(--muted); font-size:13px; line-height:1.55; text-wrap:pretty }
@media (max-width:600px) {
  .assignment { grid-template-columns:minmax(0,1fr) }
  .role-row { grid-template-columns:minmax(0,1fr) auto }
  .role-row small { grid-column:1; grid-row:2 }
  .role-row button { grid-column:2; grid-row:1 / 3 }
}
</style>
