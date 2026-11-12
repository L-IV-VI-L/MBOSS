<script setup lang="ts">
/** 字典类型与选项复用分页视图，父子资源由后端分别检查。 */
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import type { DictionaryRecord } from '../../shared/types'
import { useResourcePage } from '../useResourcePage'
import DictionaryEditor from '../DictionaryEditor.vue'

const route = useRoute()
const parentId = computed(() => route.params.dictionaryId ? String(route.params.dictionaryId) : '')
const path = computed(() => parentId.value ? `/api/infra/dictionaries/${encodeURIComponent(parentId.value)}/items/` : '/api/infra/dictionaries/')
const { rows, total, page, busy, error, load, createFields } = useResourcePage<DictionaryRecord>(() => path.value)
const editing = ref(false), selected = ref<DictionaryRecord | null>(null)
const columns = [{ title: '编码与名称', key: 'identity' }, { title: '说明', dataIndex: 'description' }, { title: '排序', key: 'sort_order' }, { title: '状态', key: 'state' }, { title: '操作', key: 'action', width: 190 }]
watch(path, () => { editing.value = false; selected.value = null; void load(1) })
function open(row: DictionaryRecord | null) { selected.value = row; editing.value = true }
function saved() { editing.value = false; selected.value = null; void load() }
</script>
<template>
  <router-link v-if="parentId" to="/dictionaries" class="text-link">返回字典类型</router-link>
  <div class="page-heading"><div><h1>{{ parentId ? '字典选项' : '数据字典' }}</h1><p>{{ parentId ? '维护当前类型的选项，编码与所属类型保存后不可修改。' : '维护通用选项类型，停用保留历史记录。' }}</p></div><a-space wrap><a-button :loading="busy" @click="load()">刷新</a-button><a-button v-if="createFields.includes('code') && createFields.includes('name')" type="primary" @click="open(null)">{{ parentId ? '新建选项' : '新建类型' }}</a-button></a-space></div>
  <a-alert v-if="error" :message="error" type="error" role="alert" show-icon class="form-alert" />
  <section class="panel table-panel"><div class="table-toolbar"><h2>{{ parentId ? '选项列表' : '字典类型' }} <span class="count-badge">{{ total }}</span></h2></div>
    <a-table :columns="columns" :data-source="rows" row-key="id" :pagination="false" :loading="busy" :scroll="{ x: 720 }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'identity'"><strong>{{ record.name ?? `字典 #${record.id}` }}</strong><div class="cell-secondary" translate="no">{{ record.code ?? '未授权查看' }}</div></template>
        <template v-else-if="column.dataIndex === 'description'">{{ record.description === undefined ? '未授权查看' : record.description || '—' }}</template>
        <template v-else-if="column.key === 'sort_order'">{{ record.sort_order ?? '未授权查看' }}</template>
        <template v-else-if="column.key === 'state'"><a-tag v-if="record.is_active !== undefined" :color="record.is_active ? 'green' : 'default'">{{ record.is_active ? '有效' : '已停用' }}</a-tag><span v-else>未授权查看</span></template>
        <template v-else-if="column.key === 'action'"><a-space wrap><a-button v-if="record.editable_fields.length" type="link" @click="open(record)">编辑</a-button><router-link v-if="!parentId" :to="`/dictionaries/${record.id}`">管理选项</router-link></a-space></template>
      </template>
    </a-table><div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
  </section>
  <DictionaryEditor v-if="editing" :path="path" :row="selected" :create-fields="createFields" @close="editing = false" @saved="saved" />
</template>
