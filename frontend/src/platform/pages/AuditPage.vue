<script setup lang="ts">
/** 审计只读页面；筛选按钮显式提交，隐藏字段不提供推断入口。 */
import { reactive, ref } from 'vue'
import { formatDateTime } from '../../shared/dateTime'
import type { AuditRecord } from '../../shared/types'
import { useResourcePage } from '../useResourcePage'
const filter = reactive({ action: '', resource_code: '', start: '', end: '' })
const applied = ref(''), localError = ref('')
const { rows, total, page, busy, error, load, queryFields } = useResourcePage<AuditRecord>(() => `/api/infra/audit/${applied.value ? '?' + applied.value : ''}`)
const columns = [{ title: '发生时间', key: 'created_at', width: 200 }, { title: '动作', dataIndex: 'action' }, { title: '资源', dataIndex: 'resource_code' }, { title: '目标', dataIndex: 'target_id' }, { title: '发起人', dataIndex: 'actor_label' }]
function search() {
  localError.value = ''
  const params = new URLSearchParams()
  for (const key of ['action', 'resource_code'] as const) if (queryFields.value.includes(key) && filter[key].trim()) params.set(key, filter[key].trim())
  if (queryFields.value.includes('created_at')) {
    // datetime-local 输入不含时区，须用与列表一致的北京时间解释筛选边界。
    for (const key of ['start', 'end'] as const) {
      if (!filter[key]) continue
      const instant = new Date(filter[key] + '+08:00')
      if (!Number.isFinite(instant.getTime())) { localError.value = '请输入有效的日期和时间。'; return }
      params.set(key, instant.toISOString())
    }
    const start = params.get('start'), end = params.get('end')
    if (start && end && start > end) { localError.value = '开始时间不能晚于结束时间。'; return }
  }
  applied.value = params.toString(); void load(1)
}
function reset() { Object.assign(filter, { action: '', resource_code: '', start: '', end: '' }); applied.value = ''; localError.value = ''; void load(1) }
</script>
<template>
  <div class="page-heading"><div><h1>安全审计</h1><p>查询已获准查看的安全事件，时间按北京时间筛选和显示。</p></div><a-button :loading="busy" @click="load()">刷新</a-button></div>
  <a-alert v-if="error || localError" :message="localError || error" type="error" role="alert" show-icon class="form-alert" />
  <section class="panel"><a-form layout="vertical" :model="filter" @finish="search"><div class="form-grid">
    <a-form-item v-if="queryFields.includes('action')" label="动作编码（精确匹配）" html-for="audit-action"><a-input id="audit-action" v-model:value="filter.action" name="audit_action" autocomplete="off" :spellcheck="false" :maxlength="64" /></a-form-item>
    <a-form-item v-if="queryFields.includes('resource_code')" label="资源编码（精确匹配）" html-for="audit-resource"><a-input id="audit-resource" v-model:value="filter.resource_code" name="audit_resource" autocomplete="off" :spellcheck="false" :maxlength="96" /></a-form-item>
    <template v-if="queryFields.includes('created_at')"><a-form-item label="开始时间" html-for="audit-start"><a-input id="audit-start" v-model:value="filter.start" type="datetime-local" step="1" name="audit_start" /></a-form-item><a-form-item label="结束时间" html-for="audit-end"><a-input id="audit-end" v-model:value="filter.end" type="datetime-local" step="1" name="audit_end" /></a-form-item></template>
  </div><a-space><a-button class="query-action" type="primary" html-type="submit" :loading="busy">查询审计</a-button><a-button :disabled="busy" @click="reset">重置筛选</a-button></a-space></a-form></section>
  <section class="panel table-panel"><div class="table-toolbar"><h2>审计事件 <span class="count-badge">{{ total }}</span></h2></div><a-table :columns="columns" :data-source="rows" row-key="id" :pagination="false" :loading="busy" :scroll="{ x: 860 }"><template #bodyCell="{ column, record }"><template v-if="column.key === 'created_at'">{{ formatDateTime(record.created_at) }}</template><template v-else>{{ record[column.dataIndex] === undefined ? '未授权查看' : record[column.dataIndex] || '—' }}</template></template></a-table><div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div></section>
</template>
