<script setup lang="ts">
/** 选定员工后查看任职历史，受限联系方式由操作人主动打开。 */
import { onMounted, reactive, ref } from 'vue'
import { errorMessage, request } from '../platform/api'
import EmployeeProjectHistory from './EmployeeProjectHistory.vue'
import EmployeeScheduleImpact from './EmployeeScheduleImpact.vue'
import './records.css'

interface Job {
  id: number; employee_no: string; hired_on: string; left_on: string | null
  probation_months: number | null; probation_ends_on: string | null; regularized_on: string | null
}
interface Assignment {
  id: number; valid_from: string; valid_to: string | null; department_name: string | null;
  position_name: string | null; job_title: string | null; grade_code: string | null; position_grade_level: number | null;
  manager_name: string | null; employment_type: string; change_type: string; change_reason: string | null
}
interface Profile { id: number; full_name: string; employment: Job | null; assignments: Assignment[]; has_probation: boolean }
interface Contacts {
  mobile: string | null; home_address: string | null; emergency_contact_name: string | null; emergency_contact_phone: string | null
}
interface PrivateDetails { contacts: Contacts; identity_registered: boolean; identity_type_code: string | null }

const props = defineProps<{ employeeId: number; employmentId: number; today: string }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const profile = ref<Profile>()
const name = ref('')
const probation = reactive({ months: '', end: '' })
const contacts = reactive({ mobile: '', home_address: '', emergency_contact_name: '', emergency_contact_phone: '' })
const identity = reactive({ type: '', number: '' })
const sensitive = ref<PrivateDetails>()
const identityEditing = ref(false)
const loading = ref(false)
const loadingSensitive = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const path = '/api/preview/employee-profiles/' + props.employeeId + '/'
const query = new URLSearchParams({ employment_id: String(props.employmentId) })

async function load() {
  loading.value = true
  error.value = ''
  try {
    const result = await request<Profile>(path + '?' + query)
    profile.value = result
    name.value = result.full_name
    probation.months = result.employment?.probation_months?.toString() ?? ''
    probation.end = result.employment?.probation_ends_on ?? ''
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    loading.value = false
  }
}

async function loadSensitive() {
  if (loadingSensitive.value) return
  loadingSensitive.value = true
  error.value = ''
  try {
    const result = await request<PrivateDetails>(path + '?' + query + '&contacts=1')
    sensitive.value = result
    Object.assign(contacts, {
      mobile: result.contacts.mobile ?? '', home_address: result.contacts.home_address ?? '',
      emergency_contact_name: result.contacts.emergency_contact_name ?? '',
      emergency_contact_phone: result.contacts.emergency_contact_phone ?? '',
    })
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    loadingSensitive.value = false
  }
}

function close() {
  if (!saving.value) emit('close')
}

async function saveProfile() {
  if (!profile.value || saving.value) return
  error.value = ''
  notice.value = ''
  if (!name.value.trim()) {
    error.value = '请填写员工姓名。'
    return
  }
  if (identityEditing.value && (!identity.type.trim() || !identity.number.trim())) {
    error.value = '请同时填写证件类型编码和证件号码，或取消本次证件登记。'
    return
  }
  const stored = sensitive.value?.contacts
  const contactChanged = stored && (Object.keys(contacts) as (keyof Contacts)[])
    .some(field => contacts[field].trim() !== (stored[field] ?? ''))
  saving.value = true
  try {
    await request(path, 'POST', {
      full_name: name.value.trim(), contacts: contactChanged ? { ...contacts } : undefined,
      identity_type_code: identityEditing.value ? identity.type.trim() : undefined,
      identity_number: identityEditing.value ? identity.number.trim() : undefined,
    })
    identityEditing.value = false
    identity.number = ''
    identity.type = ''
    profile.value.full_name = name.value.trim()
    notice.value = '档案已保存。'
    if (sensitive.value) await loadSensitive()
    emit('changed')
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

async function saveProbation() {
  if (!profile.value?.employment || saving.value) return
  error.value = ''
  notice.value = ''
  const months = probation.months.trim()
  if (months && !/^[1-9]\d*$/.test(months)) {
    error.value = '试用期月数须为正整数。'
    return
  }
  saving.value = true
  try {
    profile.value.employment = await request<Job>('/api/preview/employments/' + props.employmentId + '/probation-plan/', 'POST', {
      probation_months: months ? Number(months) : undefined, probation_ends_on: probation.end || undefined,
    })
    notice.value = '试用计划已保存。'
  } catch (failure) {
    error.value = errorMessage(failure)
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <a-modal :open="true" title="员工档案" ok-text="保存档案" :width="720" wrap-class-name="business-dialog"
    :confirm-loading="saving" :ok-button-props="{ disabled: !profile || loadingSensitive }"
    :mask-closable="false" :keyboard="!saving" @ok="saveProfile" @cancel="close">
    <a-alert v-if="error" class="business-alert" type="error" role="alert" show-icon :message="error">
      <template v-if="!profile" #action><a-button size="small" @click="load">重试</a-button></template>
    </a-alert>
    <a-alert v-if="notice" class="business-alert" type="success" role="status" show-icon :message="notice" />
    <p v-if="loading" role="status">正在读取员工档案…</p>
    <a-form v-else-if="profile" layout="vertical" :colon="false" :disabled="saving" @finish="saveProfile">
      <a-form-item label="姓名" html-for="employee-profile-name" required>
        <a-input id="employee-profile-name" v-model:value="name" :maxlength="64" />
      </a-form-item>
      <p v-if="profile.employment" class="muted">
        {{ profile.employment.employee_no }} · {{ profile.employment.hired_on }} 至 {{ profile.employment.left_on ?? '在任' }}
      </p>
      <section v-if="profile.has_probation" class="employee-profile-section" aria-labelledby="employee-probation-heading">
        <h2 id="employee-probation-heading">试用与转正</h2>
        <div class="business-grid">
          <a-form-item label="试用期（月）" html-for="employee-profile-probation">
            <a-input id="employee-profile-probation" v-model:value="probation.months" inputmode="numeric" :maxlength="10" />
          </a-form-item>
          <a-form-item label="预计结束日" html-for="employee-profile-end">
            <a-input id="employee-profile-end" v-model:value="probation.end" type="date" />
          </a-form-item>
        </div>
        <p class="muted">实际转正日期 {{ profile.employment?.regularized_on ?? '未登记' }}</p>
        <a-button size="small" :disabled="saving" @click="saveProbation">保存试用计划</a-button>
      </section>
      <section class="employee-profile-section" aria-labelledby="employee-assignments-heading">
        <h2 id="employee-assignments-heading">任职历史</h2>
        <p v-if="!profile.assignments.length" class="muted">本次任用暂无任职记录。</p>
        <ul v-else class="business-list">
          <li v-for="assignment in profile.assignments" :key="assignment.id">
            <strong>{{ assignment.employment_type }} · {{ assignment.change_type }}</strong>
            <span class="employee-profile-meta">{{ assignment.valid_from }} 至 {{ assignment.valid_to ?? '持续' }}</span>
            <div>{{ [assignment.department_name, assignment.position_name, assignment.job_title].filter(Boolean).join(' · ') || '—' }}</div>
            <span class="muted">
              {{ [
                '岗级 ' + (assignment.position_grade_level ?? '未登记'),
                assignment.grade_code && ('职级 ' + assignment.grade_code),
                assignment.manager_name && ('直属上级 ' + assignment.manager_name),
              ].filter(Boolean).join(' · ') }}
            </span>
            <p v-if="assignment.change_reason" class="muted">{{ assignment.change_reason }}</p>
          </li>
        </ul>
      </section>
      <EmployeeProjectHistory :employee-id="props.employeeId" :employment-id="props.employmentId" :disabled="saving" />
      <EmployeeScheduleImpact v-if="profile.employment" :employee-id="props.employeeId" :employment-id="props.employmentId" :today="props.today" />

      <section class="employee-profile-section" aria-labelledby="employee-private-heading">
        <h2 id="employee-private-heading">受限资料</h2>
        <a-button v-if="!sensitive" :loading="loadingSensitive" :disabled="saving" @click="loadSensitive">查看和编辑受限资料</a-button>
        <template v-else>
          <div class="business-grid">
            <a-form-item label="手机号" html-for="employee-profile-mobile">
              <a-input id="employee-profile-mobile" v-model:value="contacts.mobile" type="tel" :maxlength="32" autocomplete="off" />
            </a-form-item>
            <a-form-item label="家庭住址" html-for="employee-profile-address">
              <a-input id="employee-profile-address" v-model:value="contacts.home_address" :maxlength="255" autocomplete="off" />
            </a-form-item>
            <a-form-item label="紧急联系人" html-for="employee-profile-contact">
              <a-input id="employee-profile-contact" v-model:value="contacts.emergency_contact_name" :maxlength="64" autocomplete="off" />
            </a-form-item>
            <a-form-item label="紧急联系人电话" html-for="employee-profile-contact-phone">
              <a-input id="employee-profile-contact-phone" v-model:value="contacts.emergency_contact_phone" type="tel" :maxlength="32" autocomplete="off" />
            </a-form-item>
          </div>
          <p class="muted">{{ sensitive.identity_registered ? '证件已登记' + (sensitive.identity_type_code ? ' · ' + sensitive.identity_type_code : '') : '证件未登记' }}</p>
          <a-button v-if="!identityEditing" size="small" :disabled="saving" @click="identityEditing = true">登记或更换证件</a-button>
          <template v-else>
            <div class="business-grid">
              <a-form-item label="证件类型编码" html-for="employee-profile-identity-type" required>
                <a-input id="employee-profile-identity-type" v-model:value="identity.type" :maxlength="32" autocomplete="off" />
              </a-form-item>
              <a-form-item label="证件号码" html-for="employee-profile-identity-number" required>
                <a-input id="employee-profile-identity-number" v-model:value="identity.number" type="password" :maxlength="128" autocomplete="off" />
              </a-form-item>
            </div>
            <a-button size="small" :disabled="saving" @click="identityEditing = false; identity.number = ''; identity.type = ''">取消证件登记</a-button>
          </template>
        </template>
      </section>
    </a-form>
  </a-modal>
</template>

<style scoped>
.employee-profile-section { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--line); }
.employee-profile-meta { margin-inline-start: 10px; color: var(--muted); font-size: 13px; }
.employee-profile-section li p { margin-bottom: 0; }
</style>
