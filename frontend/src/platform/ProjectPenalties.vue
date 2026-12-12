<script setup lang="ts">
/** 在项目详情按月核对两端金额，经理可登记扣罚及依据。金额使用后端十进制结果。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { ApiError, errorMessage, request } from './api'
import { formatDateTime } from '../shared/dateTime'

type Report = { penalty_month:string; project_penalty:string|null; editable:boolean; penalty_version?:string
  source_label?:string; penalty_reference?:string; estimate_before_penalty?:string|null
  estimate_after_penalty?:string|null; review_status?:string }
const props = defineProps<{projectId:number}>()
const month = ref(''), report = ref<Report>(), unavailable = ref(false)
const amount = ref(''), reason = ref(''), editing = ref(false), key = ref('')
const busy = ref(false), saving = ref(false), failure = ref('')
const active = computed(()=>report.value?.penalty_month === month.value ? report.value : undefined)
const validAmount = computed(()=>/^\d{1,16}(?:\.\d{1,2})?$/.test(amount.value.trim()))
const base = computed(()=>'/api/pm/projects/'+props.projectId+'/penalties/')
const statuses:Record<string,string> = { ESTIMATE_UNCONFIRMED:'本月尚无已确认的结款预估。', ESTIMATE_NEEDS_REVIEW:'结款预估的依据已变更，待复核。',
  PENALTY_SOURCE_MISSING:'登记本月扣罚后可计算扣罚后预估。', PENALTY_UNRECORDED:'登记本月扣罚后可计算扣罚后预估。',
  PENALTY_NEGATIVE:'原扣罚为负数，请核对并更正。' }
let generation = 0
async function read(selected = month.value) {
  const token = ++generation
  editing.value = false
  report.value = undefined
  busy.value = true
  failure.value = ''
  unavailable.value = false
  try {
    const query = selected ? '?'+new URLSearchParams({penalty_month:selected}) : ''
    const result = await request<Report>(base.value+query)
    if(token === generation) {
      month.value = result.penalty_month
      report.value = result
    }
  } catch(err) {
    if(token !== generation) return
    // 当月缺少可核验的项目版本或账号范围受限时，服务端都可拒绝读取。保留按月重查入口。
    unavailable.value = err instanceof ApiError && err.status === 403
    if (unavailable.value && !selected) month.value = formatDateTime(new Date()).slice(0,7)
    failure.value = unavailable.value
      ? '当前账号无法查看该月的项目扣罚。请切换业务月份，或核对项目归属和查看权限。'
      : errorMessage(err)
  } finally { if(token === generation) busy.value = false }
}
function edit() {
  if(!active.value?.editable) return
  amount.value = active.value.project_penalty ?? ''
  reason.value = ''
  key.value = crypto.randomUUID()
  editing.value = true
}
async function save() {
  const original = active.value
  if(!original?.editable || !validAmount.value || !reason.value.trim() || saving.value) return
  const token = generation
  saving.value = true
  try {
    await request(base.value+'register/','POST',{penalty_month:original.penalty_month, penalty_version:original.penalty_version,
      project_penalty:amount.value.trim(), penalty_reference:reason.value.trim()},key.value)
    if(token !== generation) return
    message.success('已保存项目扣罚')
    await read(original.penalty_month)
  } catch(err) {
    if(token === generation) failure.value = errorMessage(err)
  } finally { saving.value = false }
}
watch(()=>props.projectId,()=>read(''),{immediate:true})
onBeforeUnmount(()=>{ ++generation })
</script>
<template>
  <section aria-label="项目扣罚" class="penalty-panel">
    <h3>项目扣罚与预估收入</h3>
    <form class="row" @submit.prevent="read()">
      <label>扣罚业务月<a-input v-model:value="month" type="month" required :disabled="busy || editing" /></label>
      <a-button class="query-action" html-type="submit" :disabled="!month || busy || editing">查询扣罚</a-button>
    </form>
    <p v-if="busy" role="status">正在读取项目扣罚…</p>
    <a-alert v-if="failure" :type="unavailable ? 'warning' : 'error'" :message="failure" show-icon role="alert">
      <template v-if="!unavailable" #action><a-button class="query-action" size="small" :disabled="saving" @click="read()">重新查询</a-button></template>
    </a-alert>
    <template v-if="active">
      <dl class="amounts">
        <div v-if="'estimate_before_penalty' in active"><dt>扣罚前结款预估（元）</dt><dd>{{ active.estimate_before_penalty ?? '待确认' }}</dd></div>
        <div><dt>项目扣罚（元）</dt><dd>{{ active.project_penalty ?? '未登记' }}</dd></div>
        <div v-if="'estimate_after_penalty' in active"><dt>扣罚后预估收入（元）</dt><dd>{{ active.estimate_after_penalty ?? '待核对' }}</dd></div>
      </dl>
      <p v-if="active.review_status && statuses[active.review_status]" role="status">{{ statuses[active.review_status] }}</p>
      <p v-if="active.source_label">{{ active.source_label }}<template v-if="active.penalty_reference"> · {{ active.penalty_reference }}</template></p>
      <a-button v-if="active.editable && !editing" @click="edit">{{ active.project_penalty === null ? '登记扣罚' : '更正扣罚' }}</a-button>
      <form v-if="editing" class="editor" aria-label="登记项目扣罚" @submit.prevent="save">
        <label>本月扣罚金额（元）<a-input v-model:value="amount" inputmode="decimal" placeholder="0.00" required :disabled="saving" /></label>
        <p v-if="amount && !validAmount" role="alert">请输入非负金额，最多两位小数、十六位整数。</p>
        <label>扣罚依据<a-input v-model:value="reason" required :maxlength="255" :disabled="saving" /></label>
        <div class="row"><a-button :disabled="saving" @click="editing=false">取消</a-button>
          <a-button type="primary" html-type="submit" :loading="saving" :disabled="!validAmount || !reason.trim()">保存扣罚</a-button></div>
      </form>
    </template>
  </section>
</template>
<style scoped>
.penalty-panel{margin-top:24px;max-width:680px;min-width:0;border-top:1px solid var(--line)}
.row{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap}.editor,label{display:grid;gap:6px}
.editor{max-width:480px;gap:12px;margin-top:16px}.editor .row{justify-content:flex-end}
.amounts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,155px),1fr));gap:14px;margin:18px 0 8px}
dt,p{color:var(--muted)}dd{margin:4px 0;font-size:20px;font-variant-numeric:tabular-nums}p,dd{overflow-wrap:anywhere}
</style>
