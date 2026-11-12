<script lang="ts">
/** 统一呈现班次人员变动，以及用于计划的任用与任职来源。 */
export interface StaffingIssue {
  employee_id: number; employee_name: string; role_code: string; role_name: string; effective_on: string | null; code: string
}
interface StaffingAssignment {
  assignment_valid_from: string; assignment_valid_to: string | null
  department_name: string | null; position_name: string | null
}
export interface StaffingParticipant extends StaffingAssignment {
  employee_id: number; employee_name: string; role_code: string; role_name: string
  employment_hired_on: string; employment_left_on: string | null
  assignments?: StaffingAssignment[]
}
</script>

<script setup lang="ts">
defineProps<{ issues?: StaffingIssue[]; participants?: StaffingParticipant[] }>()

const issueLabels: Record<string, string> = {
  EMPLOYMENT_NOT_COVERED: '已确认任用未覆盖计划时段',
  EMPLOYMENT_MULTIPLE: '计划时段存在重叠任用',
  ASSIGNMENT_NOT_COVERED: '已确认任职未覆盖计划时段',
  ASSIGNMENT_MULTIPLE: '计划时段存在重叠任职',
  LEGACY_BASELINE_MISSING: '原班次缺少人员来源',
  EMPLOYMENT_CHANGED: '任用来源已变化',
  ASSIGNMENT_CHANGED: '任职来源已变化',
}

const sourceChanges = new Set(['EMPLOYMENT_CHANGED', 'ASSIGNMENT_CHANGED'])
</script>

<template>
  <ul v-if="issues?.length" class="staffing-issues" aria-label="人员变动事项">
    <li v-for="(issue, index) in issues" :key="`${issue.employee_id}-${issue.role_code}-${issue.code}-${index}`">
      <strong>{{ issue.employee_name }} · {{ issue.role_name }}</strong>
      <div class="muted">
        {{ issueLabels[issue.code] ?? '人员来源待核对' }}
        <span v-if="issue.effective_on"> · {{ sourceChanges.has(issue.code) ? '生效日' : '核对日' }} {{ issue.effective_on }}</span>
      </div>
    </li>
  </ul>
  <ul v-if="participants?.length" class="staffing-issues" aria-label="任用与任职来源">
    <li v-for="person in participants" :key="`${person.employee_id}-${person.role_code}`">
      <strong>{{ person.employee_name }} · {{ person.role_name }}</strong>
      <div>任用 {{ person.employment_hired_on }} 起<span v-if="person.employment_left_on"> · 最后在职日 {{ person.employment_left_on }}</span></div>
      <!-- 多段来源已包含首段，旧快照直接读取顶层任职字段。 -->
      <div v-for="assignment in person.assignments?.length ? person.assignments : [person]" :key="assignment.assignment_valid_from" class="muted">
        任职 {{ assignment.assignment_valid_from }} 起<span v-if="assignment.assignment_valid_to">至 {{ assignment.assignment_valid_to }}（不含）</span><span v-if="assignment.department_name"> · {{ assignment.department_name }}</span><span v-if="assignment.position_name"> · {{ assignment.position_name }}</span>
      </div>
    </li>
  </ul>
</template>

<style scoped>
.staffing-issues { display: grid; gap: 8px; margin: 8px 0 0; padding: 0; list-style: none; overflow-wrap: anywhere; }
.staffing-issues strong { font-weight: 600; }
</style>
