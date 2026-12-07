<script setup lang="ts">
/** 角色列表只读取超级控制面；普通委派不借此页面获得角色清单读取权。 */
import { reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Role } from '../../shared/types'
import { errorMessage, request } from '../api'
import { usePage } from '../usePage'
import RoleEditor from '../RoleEditor.vue'
const { rows, total, page, busy, error, load } = usePage<Role>('/api/rbac/roles/')
const open = ref(false), saving = ref(false), formError = ref('')
const selected = ref<Role | null>(null)
const form = reactive({ code: '', name: '', description: '', protected: true })
const columns = [{ title: '角色名称', key: 'name' }, { title: '保护级别', key: 'protection' }, { title: '状态', key: 'status' }, { title: '操作', key: 'actions', width: 140 }]
function create() { Object.assign(form, { code: '', name: '', description: '', protected: true }); formError.value = ''; open.value = true }
async function save() {
  if (saving.value || !form.name.trim() || !form.code.trim()) return
  saving.value = true; formError.value = ''
  try { await request('/api/rbac/roles/', 'POST', form); open.value = false; message.success('空角色已创建'); await load() }
  catch (reason) { formError.value = errorMessage(reason) }
  finally { saving.value = false }
}
</script>
<template>
  <div class="page-heading"><div><h1>角色与权限</h1><p>设置角色可用的功能、数据范围和成员。</p></div><a-button type="primary" @click="create">＋ 新建角色</a-button></div>
  <a-alert v-if="error" :message="error" type="error" show-icon class="form-alert" role="alert" />
  <section class="panel table-panel"><div class="table-toolbar"><h2>全部角色 <span class="count-badge">{{ total }}</span></h2><a-button :loading="busy" @click="load()">刷新</a-button></div>
    <a-table :columns="columns" :data-source="rows" row-key="id" :loading="busy" :pagination="false" :scroll="{ x: 640 }"><template #bodyCell="{ column, record }"><template v-if="column.key === 'name'"><strong>{{ record.name }}</strong><div class="cell-secondary">{{ record.code }} <span v-if="record.description">· {{ record.description }}</span></div></template><template v-else-if="column.key === 'protection'"><a-tag :color="record.is_protected ? 'gold' : 'default'">{{ record.is_protected ? '受保护' : '普通角色' }}</a-tag><a-tag v-if="record.is_builtin">内置</a-tag></template><template v-else-if="column.key === 'status'"><a-tag :color="record.is_active ? 'green' : 'default'">{{ record.is_active ? '有效' : '已停用' }}</a-tag></template><template v-else-if="column.key === 'actions'"><span v-if="record.managed" class="muted">系统维护</span><a-button v-else type="link" @click="selected = record">配置角色</a-button></template></template></a-table>
    <div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
  </section>
  <a-modal :open="open" title="新建角色" ok-text="创建角色" :confirm-loading="saving" :ok-button-props="{ disabled: !form.name.trim() || !form.code.trim() }" @ok="save" @cancel="open = false"><a-alert v-if="formError" :message="formError" type="error" class="form-alert" role="alert" /><a-form layout="vertical"><a-form-item label="角色名称" required><a-input v-model:value="form.name" aria-label="角色名称" :maxlength="64" /></a-form-item><a-form-item label="角色编码" required><a-input v-model:value="form.code" aria-label="角色编码" :maxlength="64" /></a-form-item><a-form-item label="说明"><a-input v-model:value="form.description" aria-label="角色说明" :maxlength="255" /></a-form-item><a-form-item><a-checkbox v-model:checked="form.protected">受保护角色（用于承载敏感权限）</a-checkbox></a-form-item><p class="muted">新角色默认没有任何授权，创建后再配置。</p></a-form></a-modal>
  <RoleEditor v-if="selected" :role="selected" @close="selected = null" @saved="load()" />
</template>
