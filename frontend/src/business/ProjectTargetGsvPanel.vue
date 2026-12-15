<script setup lang="ts">
import { formatDecimal } from '../shared/decimal'
/** 按已确认的目标版本核对业务日、直播间和主播的分解目标与实播 GSV。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, reactive, ref, watch } from 'vue'
import { errorMessage, request } from '../platform/api'

type Dimension = 'DAY' | 'ROOM' | 'EMPLOYEE'
type Status = 'COMPLETE' | 'TARGET_ZERO' | 'TARGET_VALUE_MISSING' | 'SCOPE_EVIDENCE_MISSING' | 'SCOPE_CHANGED'
  | 'SCOPE_NON_UNIQUE' | 'UNSUPPORTED_PERSONAL_SCOPE' | 'PENDING_ACTIVITY' | 'NO_CONFIRMED_ACTIVITY' | 'NO_GSV_SOURCE'
  | 'INCOMPLETE_COVERAGE' | 'OVERLAP' | 'NO_LIVE_CONFIRMED'
interface EvidenceSource {
  session_id: number; metric_id: number; metric_revision: number; live_participant_id: number | null
  attribution_id: number | null; attribution_revision: number | null; gsv_capture_id: number | null; gsv_capture_revision: number | null
  start_at: string; end_at: string
  room_name?: string | null
}
interface NoLiveReview {
  revision_no: number; decision_code: 'NO_LIVE' | 'REVOKED'; basis: string
  status_code: 'CONFIRMED' | 'REVOKED' | 'STALE' | 'SUPERSEDED'; reviewed_at: string
  invalidated_at: string | null; invalidated_by_session_id: number | null
}
interface RoomEvidence {
  room_id: number; room_name: string; session_ids: number[]; blocking_session_ids: number[]; status_code?: Status
}
interface TargetObservation {
  id: number; label: string; overlap_from: string | null; overlap_through: string | null; target_gsv: string | null
  business_date?: string | null
  confirmed_gsv_subtotal: string | null; actual_gsv: string | null; completion_percent: string | null; status_code: Status
  issues: string[]; evidence: { session_ids: number[]; participant_ids: number[]; blocking_session_ids: number[]
    blocking_participant_ids: number[]; sources: EvidenceSource[]; no_live_review?: NoLiveReview | null; rooms?: RoomEvidence[]
    target_basis_code?: 'MANUAL' | 'DAY_WEIGHT' | null }
}
interface Report {
  project_name: string; period_month: string; status_code: 'READY' | 'TARGET_MISSING' | 'BREAKDOWN_MISSING'
  target_id: number | null; target_revision_no: number | null; items: TargetObservation[]
}
interface ProjectChoice { id: number; name: string; project_code: string }

const props = defineProps<{ defaultMonth: string; projects: ProjectChoice[]; projectsLoading: boolean; projectsError: string }>()
const emit = defineEmits<{ retryProjects: [] }>()
const dimensions: { value: Dimension; label: string }[] = [
  { value: 'DAY', label: '业务日' }, { value: 'ROOM', label: '直播间' }, { value: 'EMPLOYEE', label: '主播' },
]
const reports = reactive<Partial<Record<Dimension, Report>>>({})
const failures = reactive<Record<Dimension, string>>({ DAY: '', ROOM: '', EMPLOYEE: '' })
const busy = reactive<Record<Dimension, boolean>>({ DAY: false, ROOM: false, EMPLOYEE: false })
const month = ref(props.defaultMonth)
const projectId = ref<number>()
const detail = ref<TargetObservation>()
const detailDimension = ref<Dimension>('DAY')
const evidencePage = ref(1)
const evidencePageSize = 8
let queryVersion = 0

const stateLabels: Record<Status, { label: string; color: string; action?: string }> = {
  COMPLETE: { label: '覆盖完整', color: 'success' },
  TARGET_ZERO: { label: '目标为零', color: 'default', action: '可核对实播金额，零目标的完成率不适用。' },
  TARGET_VALUE_MISSING: { label: '目标金额待补齐', color: 'warning', action: '在「项目维护」的「项目月度目标」中补齐并确认该对象的 GSV 目标。' },
  SCOPE_EVIDENCE_MISSING: { label: '目标范围依据待补齐', color: 'warning', action: '在「项目月度目标」中按已确认关系预览、采用并确认目标分解。' },
  SCOPE_CHANGED: { label: '关系已变更', color: 'warning', action: '核对项目直播间或主播关系的有效期，再按当前关系更正并确认月度目标。' },
  SCOPE_NON_UNIQUE: { label: '分解对象重复', color: 'warning', action: '在「项目月度目标」中，每个直播间或员工只保留一条 GSV 分解目标。' },
  UNSUPPORTED_PERSONAL_SCOPE: { label: '人员范围待核对', color: 'warning', action: '核对人员目标是否对应单一主播关系，再确认分解目标。' },
  PENDING_ACTIVITY: { label: '实播或参与待确认', color: 'warning', action: '在实播与经营中核对待确认场次、业务日或实际参与段。' },
  NO_CONFIRMED_ACTIVITY: { label: '缺少已确认实播', color: 'default', action: '核对该期间的实播和主播实际参与记录。' },
  NO_GSV_SOURCE: { label: '缺少已确认 GSV', color: 'warning', action: '核对并确认对应经营区间或主播个人 GSV 来源。' },
  INCOMPLETE_COVERAGE: { label: '覆盖待补齐', color: 'warning', action: '在实播与经营中补齐未覆盖时段的确认经营区间或个人 GSV。' },
  OVERLAP: { label: '覆盖时段重叠', color: 'warning', action: '核对重叠的实播、经营区间或归因时段后重新查询。' },
  NO_LIVE_CONFIRMED: { label: '已确认无实播', color: 'success' },
}
const dailyStates: Partial<typeof stateLabels> = {
  SCOPE_EVIDENCE_MISSING: { label: '目标范围依据待补齐', color: 'warning', action: '在「项目月度目标」中按项目有效业务日预览、采用并确认目标分解。' },
  SCOPE_CHANGED: { label: '业务日范围已变更', color: 'warning', action: '核对项目有效期，再更正并确认月度目标。' },
  SCOPE_NON_UNIQUE: { label: '业务日目标重复', color: 'warning', action: '在「项目月度目标」中为该业务日保留一条 GSV 分解目标。' },
  OVERLAP: { label: '同直播间时段重叠', color: 'warning', action: '核对同一物理直播间内重叠的实播或经营区间。' },
}
const noLiveLabels = { CONFIRMED: '已确认', REVOKED: '已撤销', STALE: '已失效', SUPERSEDED: '已被替代' }
const dayBasisLabels = { MANUAL: '手工分解', DAY_WEIGHT: '业务日权重' }
const columns = [
  { key: 'object', title: '分解对象', width: 215 },
  { key: 'target', title: 'GSV 目标（元）', width: 150, align: 'right' as const },
  { key: 'observed', title: 'GSV 观察值（元）', width: 172, align: 'right' as const },
  { key: 'completion', title: '实播 GSV 完成率', width: 155, align: 'right' as const },
  { key: 'coverage', title: '覆盖与待核事项', width: 178 },
  { key: 'evidence', title: '操作', width: 115 },
]
const dailyColumns = columns.map(column => column.key === 'object' ? { ...column, title: '业务日', width: 140 } : column)
const projectOptions = computed(() => props.projects.map(row => ({ value: row.id, label: `${row.name} · ${row.project_code}` })))
const loading = computed(() => dimensions.some(({ value }) => busy[value]))
const canLoad = computed(() => !!projectId.value && /^\d{4}-(?:0[1-9]|1[0-2])$/.test(month.value))
const loadedReports = computed(() => Object.values(reports))
const versionMismatch = computed(() => new Set(loadedReports.value.map(report => report.target_id)).size > 1)
const visibleEvidence = computed(() => detail.value?.evidence.sources.slice((evidencePage.value - 1) * evidencePageSize,
  evidencePage.value * evidencePageSize) ?? [])
const evidenceGroups = computed(() => detail.value ? [
  { label: '已确认实播', ids: detail.value.evidence.session_ids },
  { label: '已确认参与', ids: detail.value.evidence.participant_ids },
  { label: '待核对场次', ids: detail.value.evidence.blocking_session_ids },
  { label: '待核对参与', ids: detail.value.evidence.blocking_participant_ids },
].filter(group => group.ids.length) : [])
const noLive = computed(() => detail.value?.evidence.no_live_review)
const evidenceRooms = computed(() => detail.value?.evidence.rooms ?? [])

function partial(row: TargetObservation) {
  return row.actual_gsv == null && row.confirmed_gsv_subtotal != null
}

function statusDetails(code: string, dimension: Dimension) {
  const status = code as Status
  return (dimension === 'DAY' ? dailyStates[status] : undefined) ?? stateLabels[status]
}

function displayedState(row: TargetObservation, dimension: Dimension) {
  return row.status_code === 'INCOMPLETE_COVERAGE' && partial(row)
    ? { label: '部分已确认', color: 'warning' } : statusDetails(row.status_code, dimension)
}

function issues(row: TargetObservation) {
  return [...new Set([row.status_code, ...row.issues])].flatMap(code => {
    const item = statusDetails(code, detailDimension.value)
    return item?.action ? [item] : []
  })
}

function showDetails(row: TargetObservation, dimension: Dimension) {
  evidencePage.value = 1
  detailDimension.value = dimension
  detail.value = row
}

function clearReports() {
  ++queryVersion
  detail.value = undefined
  for (const { value } of dimensions) {
    delete reports[value]
    failures[value] = ''
    busy[value] = false
  }
}

watch(() => props.defaultMonth, value => { if (!month.value) month.value = value })
watch([projectId, month], clearReports, { flush: 'sync' })

async function load() {
  if (!canLoad.value || loading.value) return
  clearReports()
  const token = queryVersion
  const query = { project_id: String(projectId.value), period_month: `${month.value}-01` }
  await Promise.all(dimensions.map(async ({ value }) => {
    busy[value] = true
    try {
      const search = new URLSearchParams({ ...query, dimension: value })
      const report = await request<Report>(`/api/preview/project-overview/target-gsv-comparison/?${search}`)
      if (token === queryVersion) {
        if (value === 'DAY') report.items.sort((first, second) => (first.business_date ?? first.label).localeCompare(second.business_date ?? second.label))
        reports[value] = report
      }
    } catch (failure) {
      if (token === queryVersion) failures[value] = errorMessage(failure)
    } finally {
      if (token === queryVersion) busy[value] = false
    }
  }))
}
</script>

<template>
  <a-alert v-if="projectsError" class="business-alert" type="error" show-icon role="alert" :message="projectsError" />
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="load">
    <a-form-item label="品牌项目" html-for="target-gsv-project" required>
      <a-select id="target-gsv-project" v-model:value="projectId" aria-label="品牌项目" show-search option-filter-prop="label"
        :loading="projectsLoading" :options="projectOptions" placeholder="选择品牌项目" not-found-content="暂无可选品牌项目" />
    </a-form-item>
    <a-form-item label="业务月份" html-for="target-gsv-month" required>
      <a-input id="target-gsv-month" v-model:value="month" type="month" />
    </a-form-item>
    <a-button v-if="projectsError" @click="emit('retryProjects')">重试读取项目</a-button>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!canLoad" :loading="loading">查看目标分解</a-button>
  </a-form>

  <a-alert v-if="versionMismatch" class="business-alert" type="warning" show-icon role="status"
    message="查询期间目标版本有更新。请重新查询，确保各表使用同一版本。" />
  <p v-if="loadedReports.length" class="muted target-gsv-scope">
    完整覆盖按已登记的确认实播或实际参与判断。没有确认 GSV 的时段保留缺失，部分确认仅显示小计。完成率采用确认实播 GSV 和对应分解目标。
  </p>
  <template v-for="item in dimensions" :key="item.value">
    <section v-if="reports[item.value] || failures[item.value] || busy[item.value]" class="business-panel business-table"
      :aria-labelledby="`target-gsv-${item.value}`">
      <div class="business-actions target-gsv-heading">
        <h2 :id="`target-gsv-${item.value}`">{{ item.label }} GSV 目标核对</h2>
        <a-tag v-if="reports[item.value]?.target_revision_no">目标版本 {{ reports[item.value]?.target_revision_no }}</a-tag>
      </div>
      <a-alert v-if="failures[item.value]" class="business-alert" type="error" role="alert" show-icon :message="failures[item.value]" />
      <div v-else-if="busy[item.value]" class="business-actions" role="status">
        <a-spin /><span class="muted">正在查询{{ item.label }}目标</span>
      </div>
      <template v-else-if="reports[item.value]">
        <p class="muted target-gsv-month" role="status">{{ reports[item.value]?.project_name }} · {{ reports[item.value]?.period_month.slice(0, 7) }}<template v-if="item.value === 'DAY' && reports.DAY?.status_code === 'READY'"> · {{ reports.DAY.items.length }} 个业务日目标</template></p>
        <p v-if="item.value === 'DAY' && reports.DAY?.status_code === 'READY'" class="muted target-gsv-month">
          按实播业务日核对，并行直播间可分别计入。同一直播间时段重叠须核对。已确认无实播时，GSV 和完成率保持空缺。
        </p>
        <a-empty v-if="reports[item.value]?.status_code !== 'READY'"
          :description="reports[item.value]?.status_code === 'TARGET_MISSING' ? '本月暂无已确认的月度目标，请在「项目维护」的「项目月度目标」中确认。'
            : `本版暂无${item.label} GSV 分解目标，请在「项目月度目标」中核对分解明细。`" />
        <a-table v-else row-key="id" :columns="item.value === 'DAY' ? dailyColumns : columns" :data-source="reports[item.value]?.items"
          :scroll="{ x: item.value === 'DAY' ? 910 : 985 }"
          :locale="{ emptyText: '本版暂无可核对的目标对象' }" :pagination="{ pageSize: 12, showSizeChanger: false }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'object'">
              <strong>{{ item.value === 'DAY' ? record.business_date ?? record.label : record.label }}</strong>
              <template v-if="item.value !== 'DAY'">
                <div v-if="record.overlap_from && record.overlap_through" class="muted">{{ record.overlap_from }} 至 {{ record.overlap_through }}</div>
                <div v-else class="muted">适用期间待核对</div>
              </template>
              <div v-else-if="record.evidence.target_basis_code" class="muted">{{ dayBasisLabels[record.evidence.target_basis_code as keyof typeof dayBasisLabels] }}</div>
            </template>
            <span v-else-if="column.key === 'target'">{{ formatDecimal(record.target_gsv) }}</span>
            <template v-else-if="column.key === 'observed'">
              <strong>{{ formatDecimal(record.actual_gsv ?? record.confirmed_gsv_subtotal) }}</strong>
              <div v-if="record.actual_gsv != null" class="muted">确认实播 GSV</div>
              <div v-else-if="record.confirmed_gsv_subtotal != null" class="muted">已确认 GSV 小计</div>
            </template>
            <span v-else-if="column.key === 'completion'">{{ record.completion_percent == null ? '—' : formatDecimal(record.completion_percent) + '%' }}</span>
            <template v-else-if="column.key === 'coverage'">
              <a-tag :color="displayedState(record, item.value)?.color">{{ displayedState(record, item.value)?.label ?? '待核对' }}</a-tag>
              <div v-if="partial(record) && record.status_code !== 'INCOMPLETE_COVERAGE'" class="muted">部分已确认</div>
              <div v-else-if="record.actual_gsv != null && record.status_code !== 'COMPLETE'" class="muted">覆盖完整</div>
              <div v-if="item.value === 'DAY' && record.evidence.no_live_review?.status_code === 'STALE'" class="muted">原无实播确认已失效</div>
              <div v-else-if="item.value === 'DAY' && record.evidence.no_live_review?.status_code === 'REVOKED'" class="muted">原无实播确认已撤销</div>
            </template>
            <a-button v-else-if="column.key === 'evidence'" type="link" size="small" @click="showDetails(record, item.value)">查看核对依据</a-button>
          </template>
        </a-table>
      </template>
    </section>
  </template>

  <a-modal v-if="detail" :open="true" :title="`${detail.label} · GSV 核对依据`" :width="720" :footer="null"
    wrap-class-name="business-dialog" @cancel="detail = undefined">
    <ul v-if="issues(detail).length" class="business-list target-gsv-evidence" aria-label="待核事项">
      <li v-for="issue in issues(detail)" :key="issue.label"><strong>{{ issue.label }}</strong><div>{{ issue.action }}</div></li>
    </ul>
    <section v-if="noLive" aria-labelledby="target-gsv-no-live" class="target-gsv-evidence">
      <h3 id="target-gsv-no-live" class="target-gsv-evidence-heading">无实播核对依据</h3>
      <div class="business-actions target-gsv-review">
        <strong>V{{ noLive.revision_no }} · {{ noLive.decision_code === 'REVOKED' ? '撤销无实播确认' : '无实播确认' }}</strong>
        <a-tag :color="noLive.status_code === 'CONFIRMED' ? 'success' : noLive.status_code === 'STALE' ? 'warning' : 'default'">
          {{ noLiveLabels[noLive.status_code] }}
        </a-tag>
        <span class="muted">{{ formatDateTime(noLive.reviewed_at) }}</span>
      </div>
      <p class="target-gsv-basis">{{ noLive.basis }}</p>
      <p v-if="noLive.invalidated_by_session_id" class="muted target-gsv-basis">
        后续实播 #{{ noLive.invalidated_by_session_id }} 使该确认失效。<template v-if="noLive.invalidated_at">{{ formatDateTime(noLive.invalidated_at) }}</template>
      </p>
    </section>
    <ul v-if="evidenceRooms.length" class="business-list target-gsv-evidence" aria-label="业务日直播间">
      <li v-for="room in evidenceRooms" :key="room.room_id">
        <div class="business-actions">
          <strong>{{ room.room_name }}</strong>
          <a-tag v-if="room.status_code" :color="statusDetails(room.status_code, 'DAY')?.color">{{ statusDetails(room.status_code, 'DAY')?.label ?? '待核对' }}</a-tag>
        </div>
        <div v-if="room.session_ids.length">已确认实播 {{ room.session_ids.map(id => `#${id}`).join('、') }}</div>
        <div v-if="room.blocking_session_ids.length">待核对场次 {{ room.blocking_session_ids.map(id => `#${id}`).join('、') }}</div>
      </li>
    </ul>
    <dl v-else-if="evidenceGroups.length" class="target-gsv-evidence">
      <template v-for="group in evidenceGroups" :key="group.label">
        <dt>{{ group.label }}</dt><dd>{{ group.ids.map(id => `#${id}`).join('、') }}</dd>
      </template>
    </dl>
    <h3 class="target-gsv-evidence-heading">确认 GSV 来源</h3>
    <p v-if="!visibleEvidence.length" class="muted">当前没有计入的确认 GSV 来源。</p>
    <ul v-else class="business-list target-gsv-evidence" aria-label="确认 GSV 来源">
      <li v-for="source in visibleEvidence" :key="`${source.metric_id}-${source.attribution_id ?? 0}`">
        <div v-if="source.room_name" class="muted">{{ source.room_name }}</div>
        <strong>{{ formatDateTime(source.start_at) }} 至 {{ formatDateTime(source.end_at) }}</strong>
        <div>实播 #{{ source.session_id }} · 经营区间 #{{ source.metric_id }} V{{ source.metric_revision }}</div>
        <div v-if="source.attribution_id">参与 #{{ source.live_participant_id }} · 归因 #{{ source.attribution_id }} V{{ source.attribution_revision }}</div>
        <div v-if="source.gsv_capture_id" class="muted">{{ source.live_participant_id ? '个人 GSV 读数' : '区间末端 GSV 读数' }} #{{ source.gsv_capture_id }} V{{ source.gsv_capture_revision }}</div>
      </li>
    </ul>
    <a-pagination v-if="detail.evidence.sources.length > evidencePageSize" v-model:current="evidencePage" size="small"
      :total="detail.evidence.sources.length" :page-size="evidencePageSize" :show-size-changer="false" />
  </a-modal>
</template>

<style scoped>
.target-gsv-heading { margin-bottom: 8px; }
.target-gsv-heading h2 { margin: 0; font-size: 17px; font-weight: 600; }
.target-gsv-scope { margin: 16px 0 8px; }
.target-gsv-month { margin: 0 0 12px; }
.target-gsv-evidence { overflow-wrap: anywhere; }
.target-gsv-evidence dt { font-weight: 600; }
.target-gsv-evidence-heading { margin: 12px 0 0; font-size: 15px; font-weight: 600; }
.target-gsv-review { margin-top: 8px; }
.target-gsv-basis { margin: 4px 0 0; white-space: pre-wrap; }
</style>
