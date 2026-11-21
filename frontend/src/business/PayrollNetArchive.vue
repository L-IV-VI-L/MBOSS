<script setup lang="ts">
/** 下载所选工资批次版本的封账实发归档。 */
import { ref, watch } from 'vue'
import { downloadAttachment, errorMessage, request } from '../platform/api'

interface ArchiveStatus {
  batch_id: number; batch_code: string; batch_revision: number; batch_kind_code: string; period_month: string
  current: boolean; closed_at: string | null; record_count: number; pending_count: number; can_export: boolean
  status_code: 'READY' | 'PENDING' | 'UNCLOSED' | 'EMPTY' | 'VOID'
}

const props = defineProps<{ batchId: number; batchLabel: string }>()
const open = ref(false)
const loading = ref(false)
const exporting = ref(false)
const failure = ref('')
const status = ref<ArchiveStatus>()
let generation = 0

const batchKinds: Record<string, string> = { REGULAR: '常规核算', SUPPLEMENT: '补差', ADHOC: '独立核算' }
const messages: Record<ArchiveStatus['status_code'], string> = {
  READY: '本批次已封账，可以下载确认实发。',
  PENDING: '请先补齐并确认本批次全部实发结果。',
  UNCLOSED: '本批次实发均已确认，请先封账再下载。',
  EMPTY: '此批次尚无工资记录。',
  VOID: '此批次版本已作废。',
}

async function load() {
  const token = ++generation
  const batch = props.batchId
  loading.value = true
  failure.value = ''
  status.value = undefined
  try {
    const result = await request<ArchiveStatus>(`/api/preview/payroll/batches/${batch}/net-archive/`)
    if (token === generation && open.value && result.batch_id === batch) status.value = result
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally {
    if (token === generation) loading.value = false
  }
}

watch([open, () => props.batchId], ([visible]) => {
  if (visible) void load()
  else { generation += 1; status.value = undefined; loading.value = false; failure.value = '' }
})

async function download() {
  const review = status.value
  if (!review?.can_export || review.batch_id !== props.batchId || exporting.value) return
  const token = generation
  exporting.value = true
  failure.value = ''
  try {
    const name = `payroll-net-archive-${review.batch_id}.csv`
    await downloadAttachment(`/api/preview/payroll/batches/${review.batch_id}/net-archive.csv`, name, 'text/csv')
    if (token === generation) open.value = false
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <a-button @click="open = true">实发归档</a-button>
  <a-modal wrap-class-name="business-dialog" :open="open" title="封账实发归档"
    ok-text="下载实发归档 CSV" cancel-text="关闭" :confirm-loading="exporting"
    :ok-button-props="{ disabled: !status?.can_export || loading }"
    :keyboard="!exporting" :mask-closable="false" @ok="download" @cancel="!exporting && (open = false)">
    <p class="archive-batch"><strong>{{ batchLabel }}</strong></p>
    <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure">
      <template #action><a-button size="small" :disabled="loading || exporting" @click="load">重新读取</a-button></template>
    </a-alert>
    <a-spin v-if="loading" aria-label="读取归档状态" />
    <template v-if="status">
      <div class="business-actions">
        <a-tag :color="status.current ? 'blue' : undefined">{{ status.current ? '当前批次版本' : '历史批次版本' }}</a-tag>
        <span>{{ status.period_month.slice(0, 7) }} · {{ batchKinds[status.batch_kind_code] }}</span>
      </div>
      <p>{{ messages[status.status_code] }}</p>
      <dl class="archive-counts" aria-label="批次实发状态">
        <div><dt>工资记录</dt><dd>{{ status.record_count }} 条</dd></div>
        <div><dt>实发待确认</dt><dd>{{ status.pending_count }} 条</dd></div>
      </dl>
      <p v-if="status.can_export" class="muted">按本版任用工号留存冻结应发、个人社保、税额和实发，供内部对账。</p>
    </template>
  </a-modal>
</template>

<style scoped>
.archive-batch { margin-bottom: 8px; overflow-wrap: anywhere; }
.archive-counts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 12px 0; }
.archive-counts dt { color: var(--muted); }
.archive-counts dd { margin: 4px 0 0; font-weight: 600; font-variant-numeric: tabular-nums; }
</style>
