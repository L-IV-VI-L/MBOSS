<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ApiError, errorMessage, request } from './api'
import { display } from './businessResources'
import ProjectPayReview from './ProjectPayReview.vue'

const props = defineProps<{ projectId: number; ruleId: number; role: string; month: string }>()
const emit = defineEmits<{ close: [] }>()
type Member = { id: number; employee_id: number; employee_name: string | null }
type ReviewContext = { project_name: string; rule_name: string; members: Member[] }
const context = ref<ReviewContext>()
const chosen = ref<Member>()
const failure = ref('')
const loading = ref(false)

async function readMembers() {
  loading.value = true
  failure.value = ''
  context.value = undefined
  chosen.value = undefined
  const query = new URLSearchParams({ project_id: String(props.projectId), role_code: props.role, period_month: props.month })
  try {
    context.value = await request<ReviewContext>(`/api/hr/custom-commission-rules/${props.ruleId}/review-members/?${query}`)
  } catch (error) {
    failure.value = error instanceof ApiError && [403, 404].includes(error.status)
      ? '当前无法办理。请返回方案库，重新核对项目、角色、月份及可用权限。' : errorMessage(error)
  } finally {
    loading.value = false
  }
}
onMounted(readMembers)
</script>

<template>
  <a-drawer open title="项目人员 · 选择核算人员" :width="'min(500px, 100vw)'" :keyboard="!chosen" @close="emit('close')">
    <p v-if="loading" role="status">正在读取当月可核算人员…</p>
    <a-alert v-else-if="failure" type="warning" show-icon role="alert" :message="failure">
      <template #action><a-button size="small" @click="readMembers">重新读取</a-button></template>
    </a-alert>
    <template v-else-if="context">
      <h2>{{ context.project_name }}</h2>
      <p class="context">{{ month }} · {{ display('role_code', role) }} · {{ context.rule_name }}</p>
      <ul><li v-for="person in context.members" :key="person.id">
        <div><strong>{{ person.employee_name || '员工 #' + person.employee_id }}</strong>
          <small v-if="person.employee_name">员工 #{{ person.employee_id }}</small></div>
        <a-button @click="chosen = person">核对当月来源</a-button>
      </li></ul>
    </template>
  </a-drawer>
  <ProjectPayReview v-if="chosen" :project-id="projectId" :member-id="chosen.id" :initial-month="month" :rule-id="ruleId"
    :name="[chosen.employee_name || '员工 #' + chosen.employee_id, display('role_code', role)].join(' · ')"
    :fields="[]" :uses-settlement="false" @close="readMembers" />
</template>

<style scoped>
h2 { margin: 0; font-size: 20px; }
.context, small { color: var(--muted); }
.context { margin: 6px 0 20px; }
ul { padding: 0; margin: 0; list-style: none; }
li { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 12px 0; border-top: 1px solid var(--line); }
small { display: block; margin-top: 2px; }
</style>
