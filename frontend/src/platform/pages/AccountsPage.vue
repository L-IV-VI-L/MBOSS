<script setup lang="ts">
/** 账号控制面只调用已有超级接口；角色按系统筛选并在账号页分配。 */
import { reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Account, Department } from '../../shared/types'
import { allPages, errorMessage, request } from '../api'
import AccountRoles from '../AccountRoles.vue'
import { usePage } from '../usePage'

const { rows, total, page, busy, error, load } = usePage<Account>('/api/core/accounts/')
const open = ref(false), saving = ref(false), formError = ref('')
const mode = ref<'create' | 'edit' | 'password'>('create')
const target = ref<Account | null>(null)
const roleAccount = ref<Account | null>(null)
const departments = ref<Department[]>([])
const form = reactive({ username: '', display_name: '', department_id: null as number | null, password: '' })
const columns = [{ title: '账号', key: 'identity' }, { title: '管理身份', key: 'identityType' }, { title: '状态', key: 'status' }, { title: '操作', key: 'actions', width: 312 }]
async function edit(kind: typeof mode.value, account: Account | null = null) {
  mode.value = kind; target.value = account; formError.value = ''
  Object.assign(form, { username: account?.username || '', display_name: account?.display_name || '', department_id: account?.department_id ?? null, password: '' })
  try { departments.value = await allPages<Department>('/api/org/departments/'); open.value = true }
  catch (reason) { error.value = errorMessage(reason) }
}
async function save() {
  saving.value = true; formError.value = ''
  try {
    if (mode.value === 'password') await request(`/api/core/accounts/${target.value!.id}/password/`, 'POST', { password: form.password })
    else {
      const data = { username: form.username, display_name: form.display_name, department_id: form.department_id ?? null }
      await request(mode.value === 'create' ? '/api/core/accounts/' : `/api/core/accounts/${target.value!.id}/`, mode.value === 'create' ? 'POST' : 'PATCH', mode.value === 'create' ? { ...data, password: form.password } : data)
    }
    open.value = false; message.success('账号已保存'); await load()
  } catch (reason) { formError.value = errorMessage(reason) }
  finally { form.password = ''; saving.value = false }
}
async function toggle(account: Account) {
  try { await request(`/api/core/accounts/${account.id}/`, 'PATCH', { is_active: !account.is_active }); message.success('账号状态已更新'); await load() }
  catch (reason) { error.value = errorMessage(reason) }
}
function close() { open.value = false; form.password = ''; formError.value = '' }
</script>
<template>
  <div class="page-heading"><div><div class="eyebrow">IDENTITY & ACCESS</div><h1>账号管理</h1><p>管理登录身份与账号状态，保持团队访问有序。</p></div><a-button type="primary" @click="edit('create')">＋ 新建账号</a-button></div>
  <a-alert v-if="error" :message="error" type="error" class="form-alert" show-icon role="alert" />
  <section class="panel table-panel"><div class="table-toolbar"><h2>全部账号 <span class="count-badge">{{ total }}</span></h2><a-button :loading="busy" @click="load()">刷新</a-button></div>
    <a-table :columns="columns" :data-source="rows" row-key="id" :loading="busy" :pagination="false" :scroll="{ x: 740 }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'identity'"><strong>{{ record.display_name || record.username }}</strong><div class="cell-secondary">{{ record.username }}</div></template>
        <template v-else-if="column.key === 'identityType'"><a-tag :color="record.is_superuser ? 'gold' : 'default'">{{ record.is_superuser ? '超级控制面' : '普通账号' }}</a-tag></template>
        <template v-else-if="column.key === 'status'"><a-tag :color="record.is_active ? 'green' : 'default'">{{ record.is_active ? '有效' : '已停用' }}</a-tag><a-tag v-if="record.must_change_password" color="orange">待改密</a-tag></template>
        <template v-else-if="column.key === 'actions'"><div class="row-actions"><a-button type="link" size="small" @click="roleAccount = record">分配角色</a-button><a-button type="link" size="small" @click="edit('edit', record)">编辑</a-button><a-button type="link" size="small" @click="edit('password', record)">重置密码</a-button><a-popconfirm :title="record.is_active ? '停用账号并使已有登录失效？' : '重新启用此账号？'" @confirm="toggle(record)"><a-button type="link" size="small" :danger="record.is_active">{{ record.is_active ? '停用' : '启用' }}</a-button></a-popconfirm></div></template>
      </template>
    </a-table><div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
  </section>
  <AccountRoles v-if="roleAccount" :account="roleAccount" @close="roleAccount = null" />
  <a-modal :open="open" :title="mode === 'create' ? '新建账号' : mode === 'edit' ? '编辑账号' : '重置密码'" :confirm-loading="saving" :ok-button-props="{ disabled: mode !== 'edit' && form.password.length < 12 }" ok-text="保存账号" @ok="save" @cancel="close">
    <a-alert v-if="formError" :message="formError" type="error" show-icon class="form-alert" role="alert" />
    <a-form layout="vertical">
      <template v-if="mode !== 'password'"><a-form-item label="登录名" required><a-input v-model:value="form.username" aria-label="账号登录名" :maxlength="64" autocomplete="off" /></a-form-item><a-form-item label="显示名称"><a-input v-model:value="form.display_name" aria-label="显示名称" :maxlength="64" /></a-form-item><a-form-item label="所属部门"><a-select v-model:value="form.department_id" aria-label="所属部门" allow-clear :options="departments.map(d => ({ value: d.id, label: d.name }))" @clear="form.department_id = null" /></a-form-item></template>
      <a-form-item v-if="mode !== 'edit'" label="初始密码" help="至少 12 个字符。首次或重置后登录必须改密。"><a-input-password v-model:value="form.password" aria-label="初始密码" autocomplete="new-password" :maxlength="256" /></a-form-item>
    </a-form>
  </a-modal>
</template>
