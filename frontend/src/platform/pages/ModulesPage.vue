<script setup lang="ts">
/** 模块启停是受保护控制面操作；页面不从开启状态推导业务权限。 */
import { ref } from 'vue'
import { message } from 'ant-design-vue'
import type { Module } from '../../shared/types'
import { errorMessage, request } from '../api'
import { usePage } from '../usePage'
const { rows, total, page, busy, error, load } = usePage<Module>('/api/rbac/modules/')
const saving = ref(false)
async function toggle(module: Module) {
  saving.value = true
  try { await request(`/api/rbac/modules/${encodeURIComponent(module.code)}/`, 'PATCH', { enabled: !module.enabled }); message.success('模块状态已更新'); await load() }
  catch (reason) { error.value = errorMessage(reason) }
  finally { saving.value = false }
}
</script>
<template>
  <div class="page-heading"><div><div class="eyebrow">PLATFORM MODULES</div><h1>模块管理</h1><p>查看已发布模块，按需启用或停用。</p></div><a-button :loading="busy" @click="load()">刷新</a-button></div>
  <a-alert v-if="error" :message="error" type="error" class="form-alert" show-icon role="alert" />
  <a-alert message="停用模块后，其业务接口和菜单将不可用。重新启用不会自动授予访问权限。" type="info" show-icon class="form-alert" />
  <a-spin :spinning="busy"><div class="module-grid"><section v-for="module in rows" :key="module.code" class="panel module-card"><div class="module-top"><span class="module-icon">{{ module.name.slice(0, 1) }}</span><a-tag :color="module.enabled ? 'green' : 'default'">{{ module.enabled ? '已启用' : '已停用' }}</a-tag></div><h2>{{ module.name }}</h2><p class="muted">{{ module.code }}</p><a-popconfirm :title="module.enabled ? '确认停用该模块？相关访问将立即停止。' : '确认启用该模块？'" @confirm="toggle(module)"><a-button :danger="module.enabled" :loading="saving">{{ module.enabled ? '停用模块' : '启用模块' }}</a-button></a-popconfirm></section></div><a-empty v-if="!busy && !rows.length" description="暂无已发布模块" /></a-spin>
  <div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
</template>
