<script setup lang="ts">
/** 按工资批次版本预检并下载已确认的财务应发交接。 */
import { ref, watch } from 'vue'
import { downloadAttachment, errorMessage, request } from '../platform/api'

interface HandoffStatus {
  batch_id: number; batch_code: string; batch_revision: number; period_month: string; current: boolean
  record_count: number; pending_count: number; can_export: boolean; status_code: 'READY' | 'PENDING' | 'EMPTY' | 'VOID'
}

const props = defineProps<{ batchId: number; batchLabel: string }>()
const open = ref(false)
const loading = ref(false)
const exporting = ref(false)
const failure = ref('')
const status = ref<HandoffStatus>()
let generation = 0
const messages: Record<HandoffStatus['status_code'], string> = {
  READY: '本批次所有工资应发均已确认，可以下载。',
  PENDING: '请先补齐任用并确认本批次待处理的应发。',
  EMPTY: '此批次尚无工资记录。',
  VOID: '此批次版本已作废。',
}

async function load() {
  const token = ++generation
  status.value = undefined
  loading.value = true
  try {
    const result = await request<HandoffStatus>(`/api/preview/payroll/batches/${props.batchId}/gross-handoff/`)
    if (token === generation && open.value) status.value = result
  } catch (error) {
    if (token === generation && open.value) failure.value = errorMessage(error)
  } finally {
    if (token === generation) loading.value = false
  }
}

watch([open, () => props.batchId], ([visible]) => {
  failure.value = ''
  if (visible) void load()
  else { generation += 1; status.value = undefined; loading.value = false }
})

async function download() {
  const review = status.value
  if (!review?.can_export || review.batch_id !== props.batchId || exporting.value) return
  exporting.value = true
  failure.value = ''
  try {
    const name = `payroll-gross-${review.batch_id}.csv`
    await downloadAttachment(`/api/preview/payroll/batches/${review.batch_id}/gross-handoff.csv`, name, 'text/csv')
    open.value = false
  } catch (error) {
    failure.value = errorMessage(error)
    await load()
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <a-button @click="open = true">财务应发交接</a-button>
  <a-modal wrap-class-name="business-dialog" :open="open" title="财务应发交接" ok-text="下载应发 CSV" cancel-text="关闭"
    :confirm-loading="exporting" :ok-button-props="{ disabled: !status?.can_export || loading }"
    :keyboard="!exporting" :mask-closable="false" @ok="download" @cancel="!exporting && (open = false)">
    <p class="handoff-batch"><strong>{{ batchLabel }}</strong></p>
    <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure">
      <template #action><a-button size="small" :disabled="loading || exporting" @click="failure = ''; load()">重新读取</a-button></template>
    </a-alert>
    <a-spin v-if="loading" aria-label="读取交接状态" />
    <template v-if="status">
      <div class="business-actions">
        <a-tag :color="status.current ? 'blue' : undefined">{{ status.current ? '当前批次版本' : '历史批次版本' }}</a-tag>
        <span>{{ status.period_month.slice(0, 7) }} 工资</span>
      </div>
      <p>{{ messages[status.status_code] }}</p>
      <dl class="handoff-counts" aria-label="批次应发状态">
        <div><dt>工资记录</dt><dd>{{ status.record_count }} 条</dd></div>
        <div><dt>待确认</dt><dd>{{ status.pending_count }} 条</dd></div>
      </dl>
      <p v-if="status.can_export" class="muted">文件含本版任用、工号、应发金额和指纹，供财务核税及后续回填核对。</p>
    </template>
  </a-modal>
</template>

<style scoped>
.handoff-batch { margin-bottom: 8px; overflow-wrap: anywhere; }
.handoff-counts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 12px 0; }
.handoff-counts dt { color: var(--muted); }
.handoff-counts dd { margin: 4px 0 0; font-weight: 600; font-variant-numeric: tabular-nums; }
</style>
