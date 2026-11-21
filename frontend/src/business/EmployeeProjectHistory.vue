<script setup lang="ts">
/** 员工档案按任用对照项目成员关系，读数来自项目管理。 */
import { ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

type Window = 'ALL' | 'SELECTED'
type Scope = 'ROOM' | 'PROJECT_MANAGEMENT' | 'PROJECT_STAFFING'
type State = 'ACTIVE' | 'UPCOMING' | 'ENDED' | 'VOID' | 'UNCONFIRMED' | 'SCOPE_UNAVAILABLE'

interface Relationship {
  relationship_id: number; project_code: string; project_name: string
  room_name: string | null; room_code: string | null; scope_code: Scope
  role_name: string; valid_from: string; valid_to: string | null; state_code: State
  employment_overlap: { from: string; through: string | null } | null
}

interface Timeline {
  employee: { id: number; name: string }
  employment: { id: number; employee_no: string; hired_on: string; left_on: string | null }
  window: Window; as_of: string; page: number; page_size: number; total: number; items: Relationship[]
}

const props = defineProps<{ employeeId: number; employmentId: number; disabled?: boolean }>()
const open = ref(false)
const loading = ref(false)
const failure = ref('')
const timeline = ref<Timeline>()
const windowScope = ref<Window>('ALL')
const regionId = `employee-project-history-${props.employeeId}`
let requestGeneration = 0

const scopeLabels = { ROOM: '直播间角色', PROJECT_MANAGEMENT: '品牌项目管理', PROJECT_STAFFING: '品牌人员安排' }
const stateLabels = {
  ACTIVE: '当前有效', UPCOMING: '尚未生效', ENDED: '已结束', VOID: '已作废', UNCONFIRMED: '未确认', SCOPE_UNAVAILABLE: '归属待核对',
}

async function load(page = 1) {
  const generation = ++requestGeneration
  const query = new URLSearchParams({ employment_id: String(props.employmentId), page: String(page), window: windowScope.value })
  loading.value = true
  failure.value = ''
  try {
    const result = await request<Timeline>(`/api/preview/employee-profiles/${props.employeeId}/project-roles/?${query}`)
    if (generation === requestGeneration) timeline.value = result
  } catch (error) {
    if (generation === requestGeneration) failure.value = errorMessage(error)
  } finally {
    if (generation === requestGeneration) loading.value = false
  }
}

function toggle() {
  open.value = !open.value
  if (open.value) void load(timeline.value?.page)
}

function changeWindow() {
  timeline.value = undefined
  void load()
}

watch(() => [props.employeeId, props.employmentId], () => {
  requestGeneration += 1
  timeline.value = undefined
  loading.value = false
  failure.value = ''
  if (open.value) void load()
})
</script>

<template>
  <section class="employee-project-history" aria-label="品牌与直播间角色历史">
    <div class="business-actions employee-project-heading">
      <h2>品牌与直播间角色</h2>
      <a-button size="small" :aria-expanded="open" :aria-controls="regionId" :disabled="disabled" @click="toggle">
        {{ open ? '收起项目角色历史' : '查看项目角色历史' }}
      </a-button>
    </div>
    <div v-show="open" :id="regionId">
      <a-radio-group v-model:value="windowScope" aria-label="项目角色历史范围" :disabled="disabled || loading" @change="changeWindow">
        <a-radio value="ALL">员工全部关系</a-radio>
        <a-radio value="SELECTED">与本次任用日期相交</a-radio>
      </a-radio-group>
      <p v-if="loading" class="muted" role="status">正在读取项目角色历史…</p>
      <a-alert v-if="failure" class="business-alert" type="error" role="alert" show-icon :message="failure">
        <template #action><a-button size="small" :disabled="disabled || loading" @click="load(timeline?.page)">重试</a-button></template>
      </a-alert>
      <template v-if="timeline">
        <p class="muted employee-project-context">
          {{ timeline.employee.name }} · 所选任用 {{ timeline.employment.employee_no }} · {{ timeline.employment.hired_on }} 至
          {{ timeline.employment.left_on ?? '持续' }}<br>
          共 {{ timeline.total }} 条关系，按 {{ timeline.as_of }} 核对当前状态。项目管理按员工记录角色，本次任用用于日期对照。
        </p>
        <p v-if="!timeline.items.length && !loading && !failure" class="muted">所选范围暂无项目角色关系。</p>
        <ul v-else class="business-list" aria-label="项目角色关系列表">
          <li v-for="row in timeline.items" :key="row.relationship_id">
            <div class="business-actions">
              <strong>{{ row.project_name }} · {{ row.role_name }}</strong>
              <a-tag :color="row.state_code === 'ACTIVE' ? 'success' : undefined">{{ stateLabels[row.state_code] }}</a-tag>
            </div>
            <div>{{ scopeLabels[row.scope_code] }}<template v-if="row.room_name"> · {{ row.room_name }} · {{ row.room_code }}</template></div>
            <div class="muted">{{ row.project_code }} · 关系 #{{ row.relationship_id }} · {{ row.valid_from }} 至
              {{ row.valid_to ? `${row.valid_to}（不含当日）` : '持续' }}</div>
            <div class="muted" v-if="row.employment_overlap">
              本次任用日期交集 {{ row.employment_overlap.from }} 至 {{ row.employment_overlap.through ?? '持续' }}
            </div>
            <div class="muted" v-else>与本次任用日期无交集</div>
          </li>
        </ul>
        <div v-if="timeline.total > timeline.page_size" class="business-actions">
          <a-button size="small" :disabled="disabled || loading || timeline.page <= 1" @click="load(timeline.page - 1)">上一页关系</a-button>
          <span class="muted">第 {{ timeline.page }} 页</span>
          <a-button size="small" :disabled="disabled || loading || timeline.page * timeline.page_size >= timeline.total"
            @click="load(timeline.page + 1)">下一页关系</a-button>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.employee-project-history { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--line); }
.employee-project-heading { justify-content: space-between; margin-bottom: 8px; }
.employee-project-heading h2 { margin: 0; }
.employee-project-context { margin: 8px 0; }
.business-list li { overflow-wrap: anywhere; }
</style>
