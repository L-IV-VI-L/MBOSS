<script setup lang="ts">
/** 签审始终针对打开时选中的申请。遇到已办或换单，须回列表重新选取。 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { display } from './businessResources'
import ScheduleCrew, { type SchedulePerson } from './ScheduleCrew.vue'

const props = defineProps<{shift:number; pending:number; decision:'approve'|'reject'}>()
const emit = defineEmits<{close:[]; refresh:[]}>()
type Plan = {planned_start_at?:string; planned_end_at?:string; status_code?:string; crew?:SchedulePerson[]}
type Review = {pending_change_id:number; base_revision_no?:number; business_date?:string; shift_code?:string; change_reason?:string; before:Plan; after:Plan}
const fields = {planned_start_at:'计划开始', planned_end_at:'计划结束', status_code:'排班状态'} as const
const review = ref<Review>(), note = ref(''), error = ref(''), loading = ref(false), saving = ref(false), stale = ref(false)
const title = computed(()=>props.decision==='approve' ? '通过改班申请' : '驳回改班申请')
const path = `/api/pm/shifts/${props.shift}/${props.decision}/`
let active = true
async function load() {
  review.value = undefined
  loading.value = true
  error.value = ''
  try {
    const data = await request<Review>(path+'?pending_change_id='+props.pending)
    if (active && data.pending_change_id===props.pending) review.value = data
  } catch (reason) {
    if (!active) return
    stale.value = reason instanceof ApiError && [403,409].includes(reason.status)
    error.value = reason instanceof ApiError && reason.status===409 ? '这份申请已办理或已更换，请关闭窗口，从排班列表重新选择。' : errorMessage(reason)
    if (stale.value) emit('refresh')
  } finally { if (active) loading.value = false }
}
async function submit() {
  if (!review.value || saving.value || !note.value.trim()) return
  saving.value = true
  error.value = ''
  try {
    await request(path,'POST',{pending_change_id:props.pending, review_note:note.value.trim()})
    if (active) {
      message.success(props.decision==='approve' ? '已通过改班申请' : '已驳回改班申请')
      emit('refresh')
      emit('close')
    }
  } catch (reason) {
    if (!active) return
    // 验证失败后重新读取同一申请，保留审核说明，避免将其带入他人刚提交的新申请。
    await load()
    if (active && review.value) error.value = errorMessage(reason)
  } finally { if (active) saving.value = false }
}
onMounted(load)
onUnmounted(()=>{ active = false })
</script>
<template>
  <a-modal open :title="title" :width="640" :confirm-loading="saving" :closable="!saving" :keyboard="!saving" :mask-closable="!saving"
    :ok-text="decision==='approve' ? '确认通过' : '确认驳回'" cancel-text="关闭"
    :ok-button-props="{disabled:!review || !note.trim() || loading, danger:decision==='reject'}" @ok="submit" @cancel="emit('close')">
    <p v-if="loading" role="status">正在读取待审申请…</p>
    <a-alert v-if="error" :message="error" type="error" role="alert" show-icon />
    <a-button v-if="error && !stale && !review && !loading" @click="load">重试</a-button>
    <template v-if="review">
      <p class="context">申请 #{{pending}}<template v-if="review.business_date"> · {{review.business_date}}</template><template v-if="review.shift_code"> · {{review.shift_code}} 班</template></p>
      <p v-if="review.change_reason" class="reason"><strong>申请原因</strong> {{review.change_reason}}</p>
      <div class="comparison">
        <section v-for="side in (['before','after'] as const)" :key="side" :aria-label="side==='before' ? '原计划' : '拟改计划'">
          <h3>{{side==='before' ? '原计划' : '拟改计划'}}</h3>
          <dl><template v-for="(label,field) in fields" :key="field"><template v-if="review[side][field] != null">
            <dt>{{label}}</dt><dd>{{display(field,review[side][field])}}</dd>
          </template></template></dl>
          <ScheduleCrew v-if="review[side].crew?.length" :people="review[side].crew!" />
          <p v-if="!Object.keys(review[side]).length">暂无可见计划内容。</p>
        </section>
      </div>
      <a-form-item label="审核说明" html-for="shift-review-note" required>
        <a-textarea id="shift-review-note" v-model:value="note" :maxlength="4000" :rows="2" :disabled="saving" />
      </a-form-item>
    </template>
  </a-modal>
</template>
<style scoped>
.context{color:var(--muted)}.reason,.comparison dd{overflow-wrap:anywhere}
.comparison{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-block:12px 18px}
.comparison section{min-width:0;padding:12px;border:1px solid var(--line);border-radius:6px}
.comparison h3{margin:0 0 8px;font-size:15px}.comparison dl{margin:0}
.comparison dt{color:var(--muted);font-size:13px}.comparison dd{margin:0 0 6px;font-variant-numeric:tabular-nums}
@media(max-width:560px){.comparison{grid-template-columns:1fr;gap:8px}.comparison dl{display:grid;grid-template-columns:auto 1fr;gap:4px 10px}.comparison dd{margin:0}}
</style>
