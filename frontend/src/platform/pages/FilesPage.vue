<script setup lang="ts">
/** 文件列表沿用共享布局；上传、内容下载和撤销独立使用服务端能力提示。 */
import { onMounted, onUnmounted, ref, shallowRef } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { Modal, message } from 'ant-design-vue'
import type { PrivateFileRecord } from '../../shared/types'
import { downloadFile, errorMessage, request, uploadFile } from '../api'
import { session } from '../session'
import { useResourcePage } from '../useResourcePage'

const { rows, total, page, busy, error, load, canUpload } = useResourcePage<PrivateFileRecord>(() => '/api/infra/files/')
const selected = shallowRef<File | null>(null), input = ref<HTMLInputElement | null>(null)
const working = ref(false), problem = ref('')
const columns = [{ title: '文件', key: 'name' }, { title: '大小', key: 'size' }, { title: '到期时间（设备时区）', key: 'expires' }, { title: '操作', key: 'action', width: 180 }]
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 })
function size(bytes?: number) { return bytes === undefined ? '未授权查看' : bytes < 1024 ? `${number.format(bytes)} B` : `${number.format(bytes / 1024)} KiB` }
function clear() { selected.value = null; if (input.value) input.value.value = '' }
function choose() {
  problem.value = ''
  const file = input.value?.files?.[0]
  if (!file) { clear(); return }
  if (!file.size || file.size > 10 * 1024 * 1024) {
    clear(); problem.value = '请选择非空且不超过 10 MiB 的文件。'; input.value?.focus(); return
  }
  selected.value = file
}
async function upload() {
  if (!selected.value || !canUpload.value || working.value) return
  working.value = true; problem.value = ''
  try { await uploadFile(selected.value); clear(); message.success('文件已上传'); await load(1) }
  catch (reason) { problem.value = errorMessage(reason) }
  finally { working.value = false }
}
async function operate(row: PrivateFileRecord, action: 'download' | 'revoke') {
  if (working.value) return
  working.value = true; problem.value = ''
  try {
    if (action === 'download') await downloadFile(row.id)
    else { await request(`/api/infra/files/${row.id}/`, 'DELETE'); message.success('文件已撤销'); await load(1) }
  } catch (reason) { problem.value = errorMessage(reason); await load() }
  finally { working.value = false }
}
/** 离开时保留未上传选择；身份或菜单撤销必须允许安全退出。 */
onBeforeRouteLeave(() => {
  if (!session.user || session.user.must_change_password || !session.menus.some(item => item.code === 'infra.file.menu.manage')) return true
  if (!selected.value && !working.value) return true
  return new Promise<boolean>(resolve => Modal.confirm({ title: '离开文件页面？', content: working.value ? '操作正在进行，离开后请刷新确认结果。' : '所选文件尚未上传，离开后需要重新选择。', okText: '离开页面', cancelText: '继续操作', onOk: () => resolve(true), onCancel: () => resolve(false) }))
})
function beforeUnload(event: BeforeUnloadEvent) { if (selected.value || working.value) event.preventDefault() }
onMounted(() => window.addEventListener('beforeunload', beforeUnload))
onUnmounted(() => window.removeEventListener('beforeunload', beforeUnload))
</script>
<template>
  <div class="page-heading"><div><h1>私有文件</h1><p>管理已授权文件；上传后保留 7 天访问有效期，撤销后停止下载。</p></div><a-button :loading="busy" :disabled="working" @click="load()">刷新</a-button></div>
  <a-alert v-if="error" :message="error" type="error" role="alert" show-icon class="form-alert" />
  <a-alert v-if="problem" :message="problem" type="error" role="alert" show-icon class="form-alert" />
  <section class="panel table-panel">
    <form v-show="canUpload || busy" class="file-upload" @submit.prevent="upload">
      <label for="private-file">选择文件</label>
      <p id="file-help" class="cell-secondary">单次上传 1 个文件，最大 10 MiB。支持 TXT、CSV、PDF、PNG、JPG、XLSX 和 DOCX；仅供下载。</p>
      <div class="inline-form"><input id="private-file" ref="input" name="private_file" autocomplete="off" type="file" accept=".txt,.csv,.pdf,.png,.jpg,.jpeg,.xlsx,.docx" aria-describedby="file-help" :disabled="working || busy || !canUpload" @change="choose"><a-button type="primary" html-type="submit" :loading="working" :disabled="!selected || !canUpload || busy">上传文件</a-button><a-button v-if="selected" :disabled="working" @click="clear">取消选择</a-button></div>
    </form>
    <div class="table-toolbar"><h2>有效文件 <span class="count-badge">{{ total }}</span></h2></div>
    <a-table :columns="columns" :data-source="rows" row-key="id" :pagination="false" :loading="busy" :scroll="{ x: 720 }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'name'"><strong>{{ record.filename ?? `文件 #${record.id}` }}</strong><div class="cell-secondary">上传于 {{ date.format(new Date(record.created_at)) }}</div></template>
        <template v-else-if="column.key === 'size'">{{ size(record.size_bytes) }}</template>
        <template v-else-if="column.key === 'expires'">{{ record.expires_at ? date.format(new Date(record.expires_at)) : '未授权查看' }}</template>
        <template v-else-if="column.key === 'action'"><a-space wrap><a-button v-if="record.can_download" type="link" :disabled="working || busy" @click="operate(record, 'download')">下载</a-button><a-popconfirm v-if="record.can_revoke" title="撤销后无法再下载此文件，确认撤销？" ok-text="确认撤销" cancel-text="取消" :disabled="working || busy" @confirm="operate(record, 'revoke')"><a-button type="link" danger :disabled="working || busy">撤销</a-button></a-popconfirm></a-space></template>
      </template>
    </a-table><div class="pagination"><a-pagination :current="page" :total="total" :page-size="20" :show-size-changer="false" :disabled="working" @change="load" /></div>
  </section>
</template>
