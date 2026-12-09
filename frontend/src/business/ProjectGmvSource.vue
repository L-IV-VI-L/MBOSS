<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 按选中的确认月报版本查看 GMV 依据。 */
import { ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'
import { gmvStatus, type GmvValue } from './project-gmv'

export type GmvSelection = GmvValue & { projectId: number; label: string }
const props = defineProps<{ selection?: GmvSelection }>()
const emit = defineEmits<{ close: [] }>()
interface RollupEvidence {
  rollup?: { days?: { business_date: string; sessions: { session_id: number; room_name: string;
    intervals: { id: number; end_capture_id: number; baseline_capture_id: number | null }[] }[] }[] }
}
const evidence = ref<RollupEvidence>()
const failure = ref('')
const loading = ref(false)
let generation = 0
async function load() {
  const token = ++generation
  evidence.value = undefined
  failure.value = ''
  loading.value = false
  const selection = props.selection
  if (!selection?.gmv_source || selection.gmv_source.source_system_code !== 'PM_ROLLUP') return
  loading.value = true
  try {
    const result = await request<RollupEvidence>(
      `/api/preview/monthly-metrics/${selection.gmv_source.id}/rollup-evidence/?project_id=${selection.projectId}`,
    )
    if (token === generation) evidence.value = result
  } catch (error) {
    if (token === generation) failure.value = errorMessage(error)
  } finally { if (token === generation) loading.value = false }
}
watch(() => props.selection, load, { immediate: true })
</script>

<template>
  <a-modal :open="!!selection" title="月度 GMV 来源" wrap-class-name="business-dialog" :width="680" @cancel="emit('close')">
    <template v-if="selection?.gmv_source">
      <p><strong>{{ selection.label }}</strong></p>
      <dl class="business-grid gmv-source-fields">
        <div><dt>月报版本</dt><dd>V{{ selection.gmv_source.revision_no }} · #{{ selection.gmv_source.id }}</dd></div>
        <div><dt>GMV 状态</dt><dd>{{ selection.gmv === null ? gmvStatus[selection.gmv_status] : formatDecimal(selection.gmv) + ' 元' }}</dd></div>
        <div><dt>来源记录</dt><dd>{{ selection.gmv_source.source_record_key }} · {{ selection.gmv_source.source_version_key }}</dd></div>
        <div><dt>来源行</dt><dd>{{ selection.gmv_source.source_line_key }}</dd></div>
      </dl>
      <a-alert v-if="selection.gmv_source.live_fact_invalidated || selection.gmv_source.no_live_invalidated"
        class="business-alert" type="warning" show-icon message="此月报的 GMV 需要复核">
        <template #description>
          <div v-if="selection.gmv_source.live_fact_invalidated">已采用的实播有确认更正。</div>
          <div v-if="selection.gmv_source.no_live_invalidated">已采用的无实播结论已失效。</div>
        </template>
      </a-alert>
      <p v-if="loading" role="status" class="muted">正在读取月报冻结依据。</p>
      <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure">
        <template #action><a-button size="small" @click="load">重试</a-button></template>
      </a-alert>
      <details v-if="evidence?.rollup?.days?.length" class="gmv-evidence">
        <summary>查看冻结的实播区间</summary>
        <div v-for="day in evidence.rollup.days" :key="day.business_date">
          <template v-if="day.sessions.length">
            <h3>{{ day.business_date }}</h3>
            <ul>
              <li v-for="session in day.sessions" :key="session.session_id">
                {{ session.room_name }} · 场次 #{{ session.session_id }}
                <ul>
                  <li v-for="interval in session.intervals" :key="interval.id">
                    区间 #{{ interval.id }} · 末端读数 #{{ interval.end_capture_id }}<template v-if="interval.baseline_capture_id">
                      · 基线读数 #{{ interval.baseline_capture_id }}</template>
                  </li>
                </ul>
              </li>
            </ul>
          </template>
        </div>
      </details>
    </template>
    <template #footer><a-button @click="emit('close')">关闭</a-button></template>
  </a-modal>
</template>

<style scoped>
.gmv-source-fields dd { margin: 4px 0 12px; overflow-wrap: anywhere; }
.gmv-source-fields dt { color: var(--muted); }
.gmv-evidence { max-height: 300px; overflow: auto; }
.gmv-evidence summary { cursor: pointer; }
</style>
