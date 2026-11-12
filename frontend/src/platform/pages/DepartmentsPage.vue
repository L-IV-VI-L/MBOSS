<script setup lang="ts">
/** 部门使用平面分页避免前端推断权限范围，改树规则交给后端。 */
import { reactive, ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Department } from '../../shared/types'
import { allPages, errorMessage, request } from '../api'
import { usePage } from '../usePage'
const { rows, total, page, busy, error, load } = usePage<Department>('/api/org/departments/')
const options = ref<Department[]>([]), target = ref<number | null>(null)
const open = ref(false), saving = ref(false), formError = ref('')
const form = reactive({ code: '', name: '', parent_id: null as number | null, is_active: true, sort_order: 0 })
const columns = [{ title: '部门名称', dataIndex: 'name' }, { title: '编码', dataIndex: 'code' }, { title: '上级部门', key: 'parent' }, { title: '状态', key: 'status' }, { title: '操作', key: 'actions' }]
async function edit(department: Department | null = null) {
  target.value = department?.id ?? null; formError.value = ''
  Object.assign(form, department ? { code: department.code, name: department.name, parent_id: department.parent_id, is_active: department.is_active, sort_order: department.sort_order } : { code: '', name: '', parent_id: null, is_active: true, sort_order: 0 })
  try { options.value = await allPages<Department>('/api/org/departments/'); open.value = true } catch (reason) { error.value = errorMessage(reason) }
}
async function save() {
  saving.value = true; formError.value = ''
  try {
    await request(target.value ? `/api/org/departments/${target.value}/` : '/api/org/departments/', target.value ? 'PATCH' : 'POST', { ...form, parent_id: form.parent_id ?? null })
    open.value = false; message.success('部门已保存'); await load()
  } catch (reason) { formError.value = errorMessage(reason) }
  finally { saving.value = false }
}
</script>
<template>
  <div class="page-heading"><div><div class="eyebrow">ORGANIZATION</div><h1>部门管理</h1><p>维护部门及上下级关系，为团队管理建立清晰结构。</p></div><a-button type="primary" @click="edit()">＋ 新建部门</a-button></div>
  <a-alert v-if="error" :message="error" type="error" show-icon class="form-alert" role="alert" />
  <section class="panel table-panel"><div class="table-toolbar"><h2>组织部门 <span class="count-badge">{{ total }}</span></h2><a-button :loading="busy" @click="load()">刷新</a-button></div>
    <a-table :columns="columns" :data-source="rows" row-key="id" :loading="busy" :pagination="false" :scroll="{ x: 650 }"><template #bodyCell="{ column, record }"><template v-if="column.key === 'parent'">{{ record.parent_id ? `部门 #${record.parent_id}` : '顶级部门' }}</template><template v-else-if="column.key === 'status'"><a-tag :color="record.is_active ? 'green' : 'default'">{{ record.is_active ? '有效' : '已停用' }}</a-tag></template><a-button v-else-if="column.key === 'actions'" type="link" size="small" @click="edit(record)">编辑</a-button></template></a-table>
    <div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
  </section>
  <a-modal :open="open" :title="target ? '编辑部门' : '新建部门'" ok-text="保存部门" :confirm-loading="saving" :ok-button-props="{ disabled: !form.name.trim() || !form.code.trim() }" @ok="save" @cancel="open = false">
    <a-alert v-if="formError" :message="formError" type="error" show-icon class="form-alert" role="alert" />
    <a-form layout="vertical"><a-form-item label="部门名称" required><a-input v-model:value="form.name" aria-label="部门名称" :maxlength="64" /></a-form-item><a-form-item label="部门编码" required><a-input v-model:value="form.code" aria-label="部门编码" :maxlength="64" placeholder="例如 operations" /></a-form-item><a-form-item label="上级部门"><a-select v-model:value="form.parent_id" aria-label="上级部门" allow-clear :options="options.filter(d => d.id !== target).map(d => ({ value: d.id, label: d.name }))" @clear="form.parent_id = null" /></a-form-item><div class="form-row"><a-form-item label="排序"><a-input-number v-model:value="form.sort_order" aria-label="排序" :min="0" :max="2147483647" :precision="0" /></a-form-item><a-form-item label="有效状态"><a-switch v-model:checked="form.is_active" aria-label="部门有效状态" /></a-form-item></div></a-form>
  </a-modal>
</template>
