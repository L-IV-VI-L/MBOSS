<script setup lang="ts">
/** 员工档案内只读查看未开始的班次及本人的任用依据。 */
import { formatDateTime } from '../shared/dateTime'
import { reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'

interface AssignmentSource {
  id: number; valid_from: string; valid_to: string | null; department_name: string | null; position_name: string | null
}
interface StaffingSource {
  role_code: string; employment_id: number | null; employment_hired_on: string | null
  employment_left_on: string | null; assignments: AssignmentSource[]
}
interface StaffingIssue { code: string; role_code: string; effective_on: string | null }
interface Impact {
  id: number; shift_key: string; revision_no: number; shift_code: string; status_code: string; business_date: string
  project_name: string; project_code: string; room_name: string; planned_start_at: string; planned_end_at: string
  roles: { code: string; name: string }[]; person_status: string; issues: StaffingIssue[]
  baseline: StaffingSource[]; current: StaffingSource[]
  selected_employment_in_baseline: boolean; selected_employment_is_current: boolean
}
interface Report {
  employment_id: number; employee_no: string; date_from: string; date_to: string
  total: number; page: number; page_size: number; items: Impact[]
}

const props = defineProps<{ employeeId: number; employmentId: number; today: string }>()
const dates = reactive({ from: props.today, to: afterDays(props.today, 6) })
const applied = ref({ ...dates })
const loading = ref(false)
const error = ref('')
const report = ref<Report>()
let generation = 0

const reviewLabels: Record<string, string> = { CLEAR: '人员来源一致', REVIEW_REQUIRED: '人员来源待复核', BLOCKED: '计划时段缺少有效覆盖' }
const issueLabels: Record<string, string> = {
  EMPLOYMENT_NOT_COVERED: '已确认任用未覆盖计划时段',
  EMPLOYMENT_MULTIPLE: '计划时段存在重叠任用',
  ASSIGNMENT_NOT_COVERED: '已确认任职未覆盖计划时段',
  ASSIGNMENT_MULTIPLE: '计划时段存在重叠任职',
  LEGACY_BASELINE_MISSING: '原班次缺少人员来源',
  EMPLOYMENT_CHANGED: '任用来源已变化',
  ASSIGNMENT_CHANGED: '任职来源已变化',
}

function afterDays(day: string, days: number) {
  const value = new Date(day + 'T00:00:00Z')
  value.setUTCDate(value.getUTCDate() + days)
  return value.toISOString().slice(0, 10)
}

function submit() {
  if (!dates.from || !dates.to || dates.from > dates.to || dates.to > afterDays(dates.from, 30)) {
    error.value = '请选择起止日期，范围最多 31 天。'
    return
  }
  applied.value = { ...dates }
  void load(1)
}

async function load(page: number) {
  const id = ++generation
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({
      employment_id: String(props.employmentId), date_from: applied.value.from, date_to: applied.value.to, page: String(page),
    })
    const result = await request<Report>(`/api/preview/employee-profiles/${props.employeeId}/schedule-impact/?${query}`)
    if (id === generation) report.value = result
  } catch (failure) {
    if (id === generation) {
      report.value = undefined
      error.value = errorMessage(failure)
    }
  } finally {
    if (id === generation) loading.value = false
  }
}

function selectedScope(item: Impact) {
  if (item.selected_employment_is_current) return '本次任用覆盖计划时段'
  if (item.selected_employment_in_baseline) return item.current.length
    ? '计划版本曾采用本次任用，当前覆盖来自同一员工的其他任用'
    : '计划版本曾采用本次任用，当前覆盖待核对'
  return item.current.length ? '当前覆盖来自同一员工的其他任用' : '尚无覆盖证据可关联到本次任用'
}

</script>

<template>
  <section class="schedule-impact" aria-labelledby="employee-schedule-impact-heading" :aria-busy="loading">
    <h2 id="employee-schedule-impact-heading">后续排班影响</h2>
    <div class="schedule-impact-filters">
      <a-form-item label="排班业务起始日" html-for="impact-schedule-from">
        <a-input id="impact-schedule-from" v-model:value="dates.from" type="date" />
      </a-form-item>
      <a-form-item label="排班业务截止日" html-for="impact-schedule-to">
        <a-input id="impact-schedule-to" v-model:value="dates.to" type="date" />
      </a-form-item>
      <a-button class="query-action" :loading="loading" @click="submit">查询后续排班</a-button>
    </div>
    <a-alert v-if="error" class="business-alert" type="error" show-icon role="alert" :message="error" />
    <template v-if="report">
      <p class="muted" role="status">本次任用 {{ report.employee_no }} · {{ report.date_from }} 至 {{ report.date_to }} · 共 {{ report.total }} 个后续班次</p>
      <a-empty v-if="!report.items.length" description="所选业务日暂无该员工未开始的计划班次" />
      <ul v-else class="business-list">
        <li v-for="item in report.items" :key="item.id">
          <strong>{{ item.project_name }} · {{ item.room_name }} · {{ item.shift_code }} 班</strong>
          <div class="muted">
            {{ formatDateTime(item.planned_start_at) }} 至 {{ formatDateTime(item.planned_end_at) }} ·
            {{ item.shift_key }} V{{ item.revision_no }} · {{ item.status_code === 'PUBLISHED' ? '已发布' : '草稿' }}
          </div>
          <div>{{ item.roles.map(role => role.name).join('、') }} · {{ reviewLabels[item.person_status] }} · {{ selectedScope(item) }}</div>
          <p v-for="(issue, index) in item.issues" :key="`${issue.role_code}-${issue.code}-${index}`" class="muted impact-issue">
            {{ issueLabels[issue.code] ?? '人员来源待核对' }}<span v-if="issue.effective_on"> · {{ issue.effective_on }}</span>
          </p>
          <details>
            <summary>查看班次任用依据</summary>
            <div v-for="source in [{ label: '当前计划版本已采用', rows: item.baseline }, { label: '按计划时段复核', rows: item.current }]"
              :key="source.label" class="impact-source">
              <strong>{{ source.label }}</strong>
              <div v-if="!source.rows.length" class="muted">无可核对的来源</div>
              <div v-for="row in source.rows" :key="row.role_code">
                <div>{{ item.roles.find(role => role.code === row.role_code)?.name ?? row.role_code }} · 任用 #{{ row.employment_id ?? '—' }}
                  <span v-if="row.employment_hired_on"> · {{ row.employment_hired_on }} 起</span></div>
                <div v-for="segment in row.assignments" :key="segment.id" class="muted">
                  任职 #{{ segment.id }} · {{ segment.department_name ?? '—' }} / {{ segment.position_name ?? '—' }} ·
                  {{ segment.valid_from }} 至 {{ segment.valid_to ? segment.valid_to + '（不含）' : '持续' }}
                </div>
              </div>
            </div>
          </details>
        </li>
      </ul>
      <a-pagination v-if="report.total > report.page_size" size="small" :current="report.page" :page-size="report.page_size"
        :total="report.total" :show-size-changer="false" :disabled="loading" @change="load" />
    </template>
  </section>
</template>

<style scoped>
.schedule-impact { margin-block: 16px; padding-top: 12px; border-top: 1px solid var(--line); }
.schedule-impact-filters { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)) auto; align-items: start; gap: 12px; }
.schedule-impact-filters > .ant-btn { margin-top: 28px; }
.impact-issue { margin: 4px 0; }
.impact-source { margin: 6px 0; overflow-wrap: anywhere; }
.schedule-impact details { margin-top: 6px; }
.schedule-impact summary { color: var(--ink); cursor: pointer; }
@media (max-width: 540px) {
  .schedule-impact-filters { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .schedule-impact-filters > .ant-btn { margin: 0 0 12px; justify-self: start; }
}
</style>
