<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { display } from './businessResources'

type Segment = {department_name:string;position_name:string;hired_on:string;effective_on?:string;employment_type_code?:string}
type Participant = {employee_id:number;full_name:string;role_code:string;issue_code?:string;before:Segment[];after:Segment[]}
type Review = {base_revision_no:number;status_code:string;fingerprint?:string;participants:Participant[]}
const props=defineProps<{shift:number;label:string}>()
const emit=defineEmits<{close:[];saved:[]}>()
const path='/api/pm/shifts/'+props.shift+'/staffing-review/'
const review=ref<Review>(), reason=ref(''), error=ref(''), loading=ref(false), saving=ref(false)
const confirmable=computed(()=>review.value?.status_code==='REVIEW_REQUIRED' && !!review.value.fingerprint)
const issues:Record<string,string>={
  ASSIGNMENT_CHANGED:'岗位或部门有变动',EMPLOYMENT_CHANGED:'雇佣记录有变动',LEGACY_BASELINE_MISSING:'缺少原任职记录',
  EMPLOYMENT_NOT_COVERED:'在职日期未覆盖整班',ASSIGNMENT_NOT_COVERED:'任职日期未覆盖整班',
  EMPLOYMENT_MULTIPLE:'在职日期重叠',ASSIGNMENT_MULTIPLE:'任职日期重叠',
}
async function load() {
  if(loading.value) return
  loading.value=true; review.value=undefined; reason.value=''; error.value=''
  try { review.value=await request<Review>(path) }
  catch(e) { error.value=errorMessage(e,'该班次当前无法复核，请刷新列表核对状态。') }
  finally { loading.value=false }
}
async function save() {
  const current=review.value
  if(!current || !confirmable.value || !reason.value.trim() || saving.value) return
  saving.value=true; error.value=''
  try {
    await request(path,'POST',{base_revision_no:current.base_revision_no,fingerprint:current.fingerprint,change_reason:reason.value.trim()})
    message.success('任职已复核，请到排班发布中发布最新版本。')
    emit('saved')
  } catch(e) {
    if(e instanceof ApiError && e.status===409) {
      await load()
      if(!error.value) error.value='班次或人事资料已更新，请核对最新信息后重新填写说明。'
    } else error.value=errorMessage(e)
  } finally { saving.value=false }
}
onMounted(load)
</script>
<template>
  <a-modal open title="核对班次任职" :width="660" :closable="!saving" :keyboard="!saving" :mask-closable="false" @cancel="emit('close')">
    <p>{{label}}</p>
    <a-alert v-if="error" role="alert" type="error" :message="error" show-icon />
    <p v-if="loading" role="status">正在核对人事资料…</p>
    <template v-if="review">
      <a-alert v-if="confirmable" type="info" show-icon message="确认后保留原班次时间和人员，更新任职依据。请另行发布新版本。" />
      <a-alert v-else-if="review.status_code==='BLOCKED'" type="warning" show-icon message="请先联系人事核对在职、任职日期，或调整班次时间和人员。当前无法确认。" />
      <a-alert v-else type="success" show-icon message="任职信息一致，无需重复复核。" />
      <article v-for="person in review.participants" :key="person.employee_id+'-'+person.role_code">
        <strong>{{person.role_code==='HOST'?'主播':'场控'}} · {{person.full_name}}</strong>
        <span v-if="person.issue_code" class="issue">{{issues[person.issue_code] || '任职有变动'}}</span>
        <div class="comparison">
          <div v-for="(list,i) in [person.before,person.after]" :key="i">
            <small>{{i?'当前任职':'排班时任职'}}</small>
            <div v-for="(job,j) in list" :key="j">
              {{job.department_name}} · {{job.position_name}}
              <small>{{job.employment_type_code ? display('employment_type_code',job.employment_type_code)+' · ' : ''}}入职 {{job.hired_on}}<template v-if="job.effective_on"> · 生效 {{job.effective_on}}</template></small>
            </div>
            <span v-if="!list.length">暂无可核对记录</span>
          </div>
        </div>
      </article>
      <label v-if="confirmable">复核说明
        <a-textarea v-model:value="reason" :maxlength="4000" :rows="2" :disabled="saving" placeholder="请填写核对结果及继续按原计划排班的原因" />
      </label>
    </template>
    <template #footer>
      <a-button :disabled="saving" @click="emit('close')">关闭</a-button>
      <a-button v-if="!confirmable" :loading="loading" @click="load">重新核对</a-button>
      <a-button v-else type="primary" :loading="saving" :disabled="!reason.trim()" @click="save">确认任职变更</a-button>
    </template>
  </a-modal>
</template>
<style scoped>
article{padding:16px 0;border-bottom:1px solid var(--border);overflow-wrap:anywhere}
.issue{color:#92400e;margin-left:12px}
.comparison{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:8px}
small{display:block;font-size:12px;color:var(--muted)}
label{display:grid;gap:6px;margin-top:16px}
</style>
