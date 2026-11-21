<script setup lang="ts">
/** 将实播和参与段的更正保存为草稿，供另一步确认。 */
import { reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

interface RevisionTarget { projectId: number; id: number; label: string; version: number; start: string; end: string }
export type LiveRevisionScope = RevisionTarget & (
  { kind: 'sessions'; day: string }
  | { kind: 'participants'; memberId?: number; share: string; members: { value: number; label: string }[] }
)

const props = defineProps<{ scope?: LiveRevisionScope }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const draft = reactive({ day: '', memberId: undefined as number | undefined, start: '', end: '', share: '', reason: '' })
const loading = ref(false)
const failure = ref('')

watch(() => props.scope, scope => {
  if (!scope) return
  Object.assign(draft, {
    day: scope.kind === 'sessions' ? scope.day : '',
    memberId: scope.kind === 'participants' ? scope.memberId : undefined,
    start: scope.start, end: scope.end, share: scope.kind === 'participants' ? scope.share : '', reason: '',
  })
  failure.value = ''
})

async function save() {
  const scope = props.scope
  if (!scope || loading.value) return
  failure.value = ''
  if (!draft.start || !draft.end || !draft.reason.trim() || (scope.kind === 'sessions' ? !draft.day : !draft.memberId)) {
    failure.value = '请补齐时段、更正原因和本次更正的必填项。'
    return
  }
  const fields = scope.kind === 'sessions'
    ? { business_date: draft.day, actual_start_at: draft.start, actual_end_at: draft.end }
    : { member_id: draft.memberId, joined_at: draft.start, left_at: draft.end, performance_share: draft.share.trim() || undefined }
  loading.value = true
  try {
    await request(`/api/preview/live-${scope.kind}/${scope.id}/revise/`, 'POST', {
      project_id: scope.projectId, correction_reason: draft.reason.trim(), ...fields,
    })
    emit('saved')
  } catch (error) {
    failure.value = errorMessage(error)
  } finally { loading.value = false }
}

function close() { if (!loading.value) emit('close') }
</script>

<template>
  <a-modal :open="!!scope" :title="scope?.kind === 'sessions' ? '更正实播场次' : '更正实际参与'"
    wrap-class-name="business-dialog" :width="680" :mask-closable="false" :confirm-loading="loading"
    ok-text="保存更正草稿" cancel-text="取消" @ok="save" @cancel="close">
    <template v-if="scope">
      <p>{{ scope.label }} · V{{ scope.version }}</p>
      <p class="muted" v-if="scope.kind === 'sessions'">新版确认后，参与段和经营读数仍归原场次。请按新版事实重新登记和复核。</p>
      <p class="muted" v-else>新版确认后，原个人归因和已采用的出勤、工资依据可继续回看。</p>
      <a-alert v-if="failure" class="business-alert" type="error" show-icon role="alert" :message="failure" />
      <a-form layout="vertical" :colon="false" :disabled="loading" @finish="save">
        <a-form-item v-if="scope.kind === 'sessions'" label="实播业务日" html-for="live-revise-day" required>
          <a-input id="live-revise-day" v-model:value="draft.day" type="date" />
        </a-form-item>
        <a-form-item v-else label="员工及房间角色" html-for="live-revise-member" required>
          <a-select id="live-revise-member" v-model:value="draft.memberId" :options="scope.members"
            aria-label="员工及房间角色" show-search option-filter-prop="label" placeholder="选择有效的房间角色关系" />
        </a-form-item>
        <div class="business-grid">
          <a-form-item label="实际开始" html-for="live-revise-start" required>
            <a-input id="live-revise-start" v-model:value="draft.start" type="datetime-local" step="0.001" />
          </a-form-item>
          <a-form-item label="实际结束" html-for="live-revise-end" required>
            <a-input id="live-revise-end" v-model:value="draft.end" type="datetime-local" step="0.001" />
          </a-form-item>
        </div>
        <a-form-item v-if="scope.kind === 'participants'" label="实际份额" html-for="live-revise-share">
          <a-input id="live-revise-share" v-model:value="draft.share" inputmode="decimal" placeholder="输入 0 到 1，未核定可留空" />
        </a-form-item>
        <a-form-item label="更正原因" html-for="live-revise-reason" required>
          <a-textarea id="live-revise-reason" v-model:value="draft.reason" :maxlength="2000" :rows="3" />
        </a-form-item>
      </a-form>
    </template>
  </a-modal>
</template>
