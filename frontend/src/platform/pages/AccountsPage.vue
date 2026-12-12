<script setup lang="ts">
/** 账号控制面只调用已有超级接口；角色按系统筛选并在账号页分配。 */
import { computed, reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import { isMainlandMobile } from '../../shared/mobile'
import type { Account, Department, Page } from '../../shared/types'
import { allPages, errorMessage, readQuery, request } from '../api'
import AccountRoles from '../AccountRoles.vue'
import { usePage } from '../usePage'

const searchText = ref(''), activeSearch = ref('')
const accountPath = '/api/core/accounts/'
const { rows, total, page, busy, error, load } = usePage<Account>(accountPath, (next, signal) => {
  const pagination = '?page='+next+'&page_size=20'
  return activeSearch.value
    ? readQuery<Page<Account>>(accountPath+'search/'+pagination, signal, {query:activeSearch.value})
    : readQuery<Page<Account>>(accountPath+pagination, signal)
})
function search(value: string) {
  searchText.value = activeSearch.value = value.trim()
  return load(1)
}
const open = ref(false), saving = ref(false), formError = ref('')
const mode = ref<'create' | 'edit' | 'password'>('create')
const target = ref<Account | null>(null)
const roleAccount = ref<Account | null>(null)
const departments = ref<Department[]>([])
const form = reactive({ username: '', display_name: '', department_id: null as number | null, password: '', login_kind: 'MOBILE' as Account['login_kind'] })
const mobileLogin = computed(() => form.login_kind === 'MOBILE')
const validLogin = computed(() => mobileLogin.value ? isMainlandMobile(form.username) : !!form.username.trim())
const canSave = computed(() => (mode.value === 'password' || validLogin.value) && (mode.value === 'edit' || form.password.length >= 12))
const columns = [{ title: '账号', key: 'identity' }, { title: '管理身份', key: 'identityType' }, { title: '状态', key: 'status' }, { title: '操作', key: 'actions', width: 312 }]
async function edit(kind: typeof mode.value, account: Account | null = null) {
  mode.value = kind; target.value = account; formError.value = ''
  Object.assign(form, { username: account?.username || '', display_name: account?.display_name || '', department_id: account?.department_id ?? null,
    password: '', login_kind: account?.login_kind ?? 'MOBILE' })
  try { departments.value = await allPages<Department>('/api/org/departments/'); open.value = true }
  catch (reason) { error.value = errorMessage(reason) }
}
async function save(assign = false) {
  if (saving.value || !canSave.value) return
  saving.value = true; formError.value = ''
  let created: Account | undefined
  try {
    if (mode.value === 'password') await request(`/api/core/accounts/${target.value!.id}/password/`, 'POST', { password: form.password })
    else {
      const data = { username: form.username, display_name: form.display_name, department_id: form.department_id ?? null }
      const creating = mode.value === 'create'
      const saved = await request<Account>(creating ? accountPath : `${accountPath}${target.value!.id}/`,
        creating ? 'POST' : 'PATCH', creating ? { ...data, password: form.password, login_kind: form.login_kind } : data)
      if (creating && assign) created = saved
      // 直接返回本次开户或改号的账号，立即可见其角色操作，不受原列表页码影响。
      if (creating || saved.username !== target.value?.username) {
        searchText.value = activeSearch.value = saved.username
      }
    }
    // 开户与授权各自提交。直接使用返回的账号，取消授权后仍可从列表继续分配。
    open.value = false
    message.success(created ? '账号已创建，请选择岗位' : '账号已保存')
    if (created) roleAccount.value = created
    await load(activeSearch.value ? 1 : page.value)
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
  <div class="page-heading"><div><h1>账号管理</h1><p>给一个账号分配多个角色，或在「角色与权限」中为多人分配同一角色。</p></div><a-button type="primary" @click="edit('create')">＋ 新建账号</a-button></div>
  <a-alert v-if="error" :message="error" type="error" class="form-alert" show-icon role="alert" />
  <section class="panel table-panel"><div class="table-toolbar"><h2>{{ activeSearch ? '查询结果' : '全部账号' }} <span class="count-badge">{{ total }}</span></h2><a-button :loading="busy" @click="load()">刷新</a-button></div>
    <form class="account-search" aria-label="账号查询" @submit.prevent="search(searchText)">
      <a-input v-model:value="searchText" aria-label="登录名或显示名称" placeholder="手机号、登录名或显示名称" :maxlength="64" />
      <a-button class="query-action" html-type="submit">查询</a-button><a-button v-if="activeSearch" @click="search('')">查看全部</a-button>
    </form>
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
  <a-modal :open="open" :title="mode === 'create' ? '新建账号' : mode === 'edit' ? '编辑账号' : '重置密码'" :mask-closable="!saving" :closable="!saving" @cancel="close">
    <template #footer>
      <a-button :disabled="saving" @click="close">取消</a-button>
      <a-button :type="mode === 'create' ? 'default' : 'primary'" :loading="saving && mode !== 'create'" :disabled="saving || !canSave" @click="save()">保存账号</a-button>
      <a-button v-if="mode === 'create'" type="primary" :loading="saving" :disabled="!canSave || !form.department_id" @click="save(true)">保存并分配角色</a-button>
    </template>
    <a-alert v-if="formError" :message="formError" type="error" show-icon class="form-alert" role="alert" />
    <a-form layout="vertical">
      <a-form-item v-if="mode === 'create'" label="登录方式" html-for="account-login-kind">
        <a-radio-group id="account-login-kind" v-model:value="form.login_kind" aria-label="登录方式" @change="form.username = ''">
          <a-radio-button value="MOBILE">员工手机号</a-radio-button>
          <a-radio-button value="NAMED">管理用用户名</a-radio-button>
        </a-radio-group>
      </a-form-item>
      <template v-if="mode !== 'password'">
        <a-form-item v-if="mobileLogin" label="登录手机号" html-for="account-mobile" required
          :validate-status="form.username && !validLogin ? 'error' : undefined" help="填写 11 位中国大陆手机号，员工用此号码登录。">
          <a-input id="account-mobile" v-model:value="form.username" type="tel" inputmode="numeric" autocomplete="off" :maxlength="11" />
        </a-form-item>
        <a-form-item v-else label="登录名" html-for="account-username" required>
          <a-input id="account-username" v-model:value="form.username" aria-label="账号登录名" :maxlength="64" autocomplete="off" />
        </a-form-item>
        <a-form-item label="显示名称"><a-input v-model:value="form.display_name" aria-label="显示名称" :maxlength="64" /></a-form-item>
        <a-form-item label="所属部门" :help="mode === 'create' ? '选择所属部门后可直接分配岗位。' : undefined"><a-select v-model:value="form.department_id" aria-label="所属部门" allow-clear :options="departments.map(d => ({ value: d.id, label: d.name }))" @clear="form.department_id = null" /></a-form-item>
      </template>
      <a-form-item v-if="mode !== 'edit'" label="初始密码" help="至少 12 个字符。首次或重置后登录必须改密。"><a-input-password v-model:value="form.password" aria-label="初始密码" autocomplete="new-password" :maxlength="256" /></a-form-item>
    </a-form>
  </a-modal>
</template>
<style scoped>
.account-search { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:0 0 12px }
.account-search .ant-input { flex:0 1 18rem; min-width:8rem }
</style>
