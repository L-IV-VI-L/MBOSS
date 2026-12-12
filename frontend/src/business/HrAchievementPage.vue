<script setup lang="ts">
/** 按历史任职、品牌和实播角色查询参与段及个人归因。 */
import { formatDateTime } from '../shared/dateTime'
import { computed, onMounted, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import './records.css'

type Kind = 'project' | 'department' | 'employee' | 'position'
type Option = { id: number; label: string }
type History = 'RESOLVED' | 'EMPLOYMENT_AMBIGUOUS' | 'EMPLOYMENT_MISSING' | 'ASSIGNMENT_AMBIGUOUS' | 'ASSIGNMENT_MISSING' | 'POSITION_UNLINKED'
type Gsv = 'CONFIRMED' | 'MISSING' | 'INCOMPLETE' | 'NEEDS_REVIEW' | 'MULTIPLE' | 'HISTORICAL'
interface Participant {
  participant_id: number; participant_revision: number; session_revision: number; session_key: string
  project_code: string; project_name: string; room_name: string; business_date: string; employee_name: string
  employee_no: string | null; department_name: string | null; position_name: string | null
  employment_type_code: string | null; history_status: History; role_name: string
  joined_at: string; left_at: string; duration_seconds: number
}
interface Row extends Participant { gsv_status: Gsv; personal_gsv: string | null }
interface Attribution {
  attribution_id: number; attribution_revision: number; status_code: Gsv; method_name: string
  personal_gsv: string | null; interval_id: number; interval_revision: number; interval_start_at: string; interval_end_at: string
  capture_id: number | null; capture_revision: number | null
  source_record_key: string | null; source_version_key: string | null; source_line_key: string | null
}
interface Page<T> { items: T[]; page: number; page_size: number; total: number }
interface Detail extends Page<Attribution> { participant: Participant; current: boolean }

const endpoint = '/api/preview/hr-achievement/'
const filters: { kind: Kind; label: string }[] = [
  { kind: 'project', label: '品牌项目' }, { kind: 'department', label: '历史部门' },
  { kind: 'employee', label: '员工' }, { kind: 'position', label: '人事岗位' },
]
const filter = reactive({
  start: '', end: '', project: undefined as number | undefined, department: undefined as number | undefined,
  employee: undefined as number | undefined, position: undefined as number | undefined,
  employmentType: undefined as string | undefined, role: undefined as string | undefined,
})
const applied = ref<URLSearchParams>()
function optionState() {
  return { rows: [] as Option[], loading: false, hasMore: false, failure: '', generation: 0 }
}
const options = reactive({
  project: optionState(), department: optionState(), employee: optionState(), position: optionState(),
})
const selected = reactive<Partial<Record<Kind, Option>>>({})
const report = ref<Page<Row>>()
const loading = ref(false)
const failure = ref('')
const opened = ref<Participant>()
const detail = ref<Detail>()
const detailLoading = ref(false)
const detailFailure = ref('')
let queryGeneration = 0
let detailGeneration = 0

// 正式、试用、实习、兼职沿用任职原分类，按单一类别精确查询。
const employmentLabels: Record<string, string> = { REGULAR: '全职（正式）', PROBATION: '试用', INTERN: '实习', PART_TIME: '兼职' }
const employmentOptions = Object.entries(employmentLabels).map(([value, label]) => ({ value, label }))
const roleOptions = [
  { value: 'HOST', label: '主播' }, { value: 'CONTROL', label: '场控' }, { value: 'CONTENT', label: '内容' },
  { value: 'OPERATOR', label: '运营' }, { value: 'PM', label: 'PM' },
]
const historyLabels: Record<History, string> = {
  RESOLVED: '已匹配', EMPLOYMENT_AMBIGUOUS: '同日任用重叠', EMPLOYMENT_MISSING: '缺少历史任用',
  ASSIGNMENT_AMBIGUOUS: '同日任职重叠', ASSIGNMENT_MISSING: '缺少历史任职', POSITION_UNLINKED: '原岗位未关联目录',
}
const gsvLabels: Record<Gsv, string> = {
  CONFIRMED: '已确认', MISSING: '缺少个人 GSV', INCOMPLETE: '部分归因缺少 GSV',
  NEEDS_REVIEW: '来源待复核', MULTIPLE: '多条确认归因', HISTORICAL: '历史来源',
}
const columns = [
  { title: '业务日及场次', key: 'business', width: 162 },
  { title: '品牌项目及直播间', key: 'project', width: 184 },
  { title: '员工及历史任职', key: 'employee', width: 222 },
  { title: '实播角色', key: 'role', width: 100 },
  { title: '实际参与时长', key: 'duration', width: 125 },
  { title: '个人 GSV（元）', key: 'gsv', width: 150 },
  { title: '操作', key: 'action', width: 94 },
]
const canSearch = computed(() => !!filter.start && !!filter.end && !loading.value)

async function loadOptions(kind: Kind, value = '') {
  const state = options[kind]
  const generation = ++state.generation
  state.loading = true
  state.failure = ''
  try {
    const query = new URLSearchParams({ kind, q: value.trim().slice(0, 128) })
    const result = await request<{ items: Option[]; has_more: boolean }>(`${endpoint}options/?${query}`)
    if (generation === state.generation) { state.rows = result.items; state.hasMore = result.has_more }
  } catch (error) {
    if (generation === state.generation) { state.rows = []; state.failure = errorMessage(error) }
  } finally { if (generation === state.generation) state.loading = false }
}

function choices(kind: Kind) {
  const current = selected[kind]
  const rows = options[kind].rows
  const available = current && !rows.some(row => row.id === current.id) ? [current, ...rows] : rows
  return available.map(row => ({ value: row.id, label: row.label }))
}

function choose(kind: Kind, id: number | undefined) {
  filter[kind] = id
  selected[kind] = options[kind].rows.find(row => row.id === id) ?? (selected[kind]?.id === id ? selected[kind] : undefined)
  if (id === undefined) void loadOptions(kind)
}

async function loadPage(page: number) {
  if (!applied.value) return
  const generation = ++queryGeneration
  const query = new URLSearchParams(applied.value)
  query.set('page', String(page))
  loading.value = true
  failure.value = ''
  try {
    const result = await request<Page<Row>>(`${endpoint}?${query}`)
    if (generation === queryGeneration) report.value = result
  } catch (error) {
    if (generation === queryGeneration) { report.value = undefined; failure.value = errorMessage(error) }
  } finally { if (generation === queryGeneration) loading.value = false }
}

function submit() {
  if (!canSearch.value) return
  failure.value = ''
  const days = (Date.parse(filter.end) - Date.parse(filter.start)) / 86400000
  if (!Number.isFinite(days) || days < 0 || days >= 93) {
    failure.value = '请选择连续 1 至 93 天的业务日。'
    return
  }
  const query = new URLSearchParams({ start_on: filter.start, end_on: filter.end })
  for (const { kind } of filters) {
    const id = filter[kind]
    if (id) query.set(`${kind}_id`, String(id))
  }
  if (filter.employmentType) query.set('employment_type_code', filter.employmentType)
  if (filter.role) query.set('role_code', filter.role)
  applied.value = query
  report.value = undefined
  void loadPage(1)
}

async function loadDetail(row: Participant, page = 1) {
  const generation = ++detailGeneration
  opened.value = row
  detailLoading.value = true
  detailFailure.value = ''
  detail.value = undefined
  try {
    const result = await request<Detail>(`${endpoint}${row.participant_id}/?page=${page}`)
    if (generation === detailGeneration) detail.value = result
  } catch (error) {
    if (generation === detailGeneration) detailFailure.value = errorMessage(error)
  } finally { if (generation === detailGeneration) detailLoading.value = false }
}

function closeDetail() {
  detailGeneration += 1
  opened.value = undefined
  detail.value = undefined
}

onMounted(async () => {
  for (const { kind } of filters) void loadOptions(kind)
  try {
    const result = await request<{ today: string }>('/api/preview/options/')
    if (!filter.start && !filter.end) {
      filter.start = result.today.slice(0, 7) + '-01'
      filter.end = result.today
    }
  } catch (error) { failure.value = errorMessage(error) }
})
</script>

<template>
  <div class="page-heading"><h1>业绩来源查询</h1></div>
  <a-form class="business-panel business-row" layout="vertical" :colon="false" @submit="submit">
    <a-form-item label="开始业务日" html-for="achievement-start" required>
      <a-input id="achievement-start" v-model:value="filter.start" type="date" />
    </a-form-item>
    <a-form-item label="截止业务日" html-for="achievement-end" required>
      <a-input id="achievement-end" v-model:value="filter.end" type="date" />
    </a-form-item>
    <a-form-item v-for="{ kind, label } in filters" :key="kind" :label="label" :html-for="`achievement-${kind}`"
      :help="options[kind].failure || (kind === 'employee' ? '按姓名或历史工号搜索。' : options[kind].hasMore ? '可输入名称或编码缩小范围。' : undefined)">
      <a-select :id="`achievement-${kind}`" :value="filter[kind]" :aria-label="label" allow-clear show-search
        :options="choices(kind)" :loading="options[kind].loading" :filter-option="false" :placeholder="`全部${label}`"
        @search="loadOptions(kind, $event)" @update:value="choose(kind, $event)" />
    </a-form-item>
    <a-form-item label="用工类型" html-for="achievement-employment-type">
      <a-select id="achievement-employment-type" v-model:value="filter.employmentType" aria-label="用工类型"
        allow-clear :options="employmentOptions" placeholder="全部用工类型" />
    </a-form-item>
    <a-form-item label="实播角色" html-for="achievement-role">
      <a-select id="achievement-role" v-model:value="filter.role" aria-label="实播角色"
        allow-clear :options="roleOptions" placeholder="全部实播角色" />
    </a-form-item>
    <a-button class="query-action" type="primary" html-type="submit" :disabled="!canSearch" :loading="loading">查询业绩来源</a-button>
  </a-form>
  <a-alert v-if="failure" class="business-alert" type="error" show-icon :message="failure" />
  <section class="business-panel business-table" aria-label="业绩来源结果">
    <p v-if="report" role="status" class="muted">共 {{ report.total }} 条确认实播参与段。部门、岗位和用工类型取实播业务日的历史任职。</p>
    <a-table row-key="participant_id" :columns="columns" :data-source="report?.items ?? []"
      :pagination="false" :loading="loading" :scroll="{ x: 1037 }"
      :locale="{ emptyText: applied ? '所选范围暂无匹配的确认实播参与段' : '选择业务日范围后查询' }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'business'">{{ record.business_date }}<br><span class="muted">{{ record.session_key }}</span></template>
        <template v-else-if="column.key === 'project'"><strong>{{ record.project_name }}</strong><br><span class="muted">{{ record.room_name }}</span></template>
        <template v-else-if="column.key === 'employee'">
          <strong>{{ record.employee_name }}</strong><span v-if="record.employee_no" class="muted"> · {{ record.employee_no }}</span>
          <div v-if="record.department_name || record.employment_type_code" class="muted">
            {{ record.department_name ?? '部门待核对' }}<template v-if="record.employment_type_code"> · {{ employmentLabels[record.employment_type_code] ?? record.employment_type_code }}</template>
          </div>
          <div>{{ record.position_name ?? historyLabels[record.history_status as History] }}</div>
          <span v-if="record.position_name && record.history_status !== 'RESOLVED'" class="muted">{{ historyLabels[record.history_status as History] }}</span>
        </template>
        <template v-else-if="column.key === 'role'">{{ record.role_name }}</template>
        <template v-else-if="column.key === 'duration'">{{ record.duration_seconds }} 秒</template>
        <template v-else-if="column.key === 'gsv'">
          <span v-if="record.personal_gsv !== null" class="achievement-number">{{ record.personal_gsv }}</span>
          <span v-else class="muted">{{ gsvLabels[record.gsv_status as Gsv] }}</span>
        </template>
        <a-button v-else-if="column.key === 'action'" type="link" size="small" @click="loadDetail(record)">查看归因</a-button>
      </template>
    </a-table>
    <div v-if="report && report.total > report.page_size" class="business-actions achievement-paging">
      <a-button :disabled="loading || report.page <= 1" @click="loadPage(report.page - 1)">上一页</a-button>
      <span>第 {{ report.page }} 页</span>
      <a-button :disabled="loading || report.page * report.page_size >= report.total" @click="loadPage(report.page + 1)">下一页</a-button>
    </div>
  </section>
  <a-modal :open="!!opened" title="实播归因依据" :width="680" wrap-class-name="business-dialog" :footer="null" @cancel="closeDetail">
    <p v-if="detailLoading" role="status" class="muted">正在读取归因依据…</p>
    <a-alert v-if="detailFailure" class="business-alert" type="error" show-icon :message="detailFailure" />
    <template v-if="detail && opened">
      <p><strong>{{ detail.participant.project_name }} · {{ detail.participant.room_name }}</strong></p>
      <p>{{ detail.participant.employee_name }}<template v-if="detail.participant.employee_no"> · {{ detail.participant.employee_no }}</template> · {{ detail.participant.role_name }}
        <br><span class="muted">{{ detail.participant.department_name ?? '部门待核对' }} · {{ detail.participant.position_name ?? '岗位待核对' }}
          <template v-if="detail.participant.employment_type_code"> · {{ employmentLabels[detail.participant.employment_type_code] ?? detail.participant.employment_type_code }}</template></span></p>
      <p class="muted">{{ detail.participant.business_date }} · 场次 V{{ detail.participant.session_revision }} · 参与段 V{{ detail.participant.participant_revision }}
        <a-tag v-if="!detail.current">历史参与段</a-tag><br>
        实际参与 {{ formatDateTime(detail.participant.joined_at) }} 至 {{ formatDateTime(detail.participant.left_at) }}（北京时间）</p>
      <p v-if="!detail.items.length" class="muted">该参与段暂无确认归因。</p>
      <ul v-else class="business-list">
        <li v-for="source in detail.items" :key="source.attribution_id">
          <div class="business-actions"><strong>归因 #{{ source.attribution_id }} · V{{ source.attribution_revision }}</strong>
            <a-tag>{{ gsvLabels[source.status_code] }}</a-tag></div>
          <div>个人 GSV {{ source.personal_gsv ?? '—' }}<template v-if="source.personal_gsv !== null"> 元</template> · {{ source.method_name }}</div>
          <div class="muted">经营区间 #{{ source.interval_id }} · V{{ source.interval_revision }} ·
            {{ formatDateTime(source.interval_start_at) }} 至 {{ formatDateTime(source.interval_end_at) }}</div>
          <div v-if="source.capture_id !== null" class="muted">个人读数 #{{ source.capture_id }} · V{{ source.capture_revision }} ·
            {{ source.source_record_key }} / {{ source.source_version_key }} / {{ source.source_line_key }}</div>
        </li>
      </ul>
      <div v-if="detail.total > detail.page_size" class="business-actions achievement-paging">
        <a-button :disabled="detail.page <= 1" @click="loadDetail(opened, detail.page - 1)">上一页归因</a-button>
        <span>第 {{ detail.page }} 页</span>
        <a-button :disabled="detail.page * detail.page_size >= detail.total" @click="loadDetail(opened, detail.page + 1)">下一页归因</a-button>
      </div>
    </template>
  </a-modal>
</template>

<style scoped>
.achievement-paging { margin-block-start: 12px; }
.achievement-number { font-variant-numeric: tabular-nums; }
.business-row :deep(.ant-select) { min-width: min(190px, 100%); }
.business-list li { overflow-wrap: anywhere; }
</style>
