<script setup lang="ts">
/** 普通委派独立页面；不读取超级角色、账号或权限目录。 */
import { onMounted, onUnmounted, ref } from 'vue'
import type { DelegatedRole } from '../../shared/types'
import { usePage } from '../usePage'
import DelegatedRoleEditor from '../DelegatedRoleEditor.vue'

const { rows, total, page, busy, error, load } = usePage<DelegatedRole>('/api/rbac/delegated-roles/')
const selected = ref<number | null>(null)
const columns = [{ title: '角色', key: 'name' }, { title: '状态', key: 'state' }, { title: '操作', key: 'action', width: 130 }]
function refresh() { if (document.visibilityState === 'visible') void load() }
onMounted(() => { window.addEventListener('focus', refresh); document.addEventListener('visibilitychange', refresh) })
onUnmounted(() => { window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh) })
</script>

<template>
  <div class="page-heading"><div><h1>受限角色管理</h1><p>查看已委派的普通角色，在获准范围内维护信息和成员。</p></div><a-button :loading="busy" @click="load()">刷新</a-button></div>
  <a-alert v-if="error" :message="error" type="error" class="form-alert" show-icon role="alert" />
  <section class="panel table-panel">
    <div class="table-toolbar"><h2>已委派角色 <span class="count-badge">{{ total }}</span></h2></div>
    <a-table :columns="columns" :data-source="rows" row-key="id" :loading="busy" :pagination="false" :scroll="{ x: 520 }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'name'"><strong>{{ record.name ?? `角色 #${record.id}` }}</strong><div v-if="record.description !== undefined" class="cell-secondary">{{ record.description }}</div></template>
        <template v-else-if="column.key === 'state'"><a-tag v-if="record.is_active !== undefined" :color="record.is_active ? 'green' : 'default'">{{ record.is_active ? '有效' : '已停用' }}</a-tag><span v-else class="muted">未授权查看</span></template>
        <a-button v-else-if="column.key === 'action'" type="link" @click="selected = record.id">查看与管理</a-button>
      </template>
    </a-table>
    <div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
  </section>
  <DelegatedRoleEditor v-if="selected !== null" :key="selected" :role-id="selected" @close="selected = null" @saved="load()" />
</template>
