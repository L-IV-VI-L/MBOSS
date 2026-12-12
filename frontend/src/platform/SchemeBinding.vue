<script setup lang="ts">
/** 两个入口共用项目选择逻辑，项目备选和个人当前方案分别显示。 */
import { computed, onMounted, ref } from 'vue'
import { allPages, ApiError, errorMessage, request } from './api'
import { message } from 'ant-design-vue'
import { bases, ruleText, type Scheme } from './commissionSchemes'
import { boundSchemeLabel, readProjectBindings, type ProjectBindings } from './schemeBindings'
const props=defineProps<{projectId:number;scheme?:Scheme;initialEmployee?:number}>()
const emit=defineEmits<{bound:[id:number]}>()
const busy=ref(false), error=ref(''), loaded=ref(false), schemes=ref<Scheme[]>([])
const state=ref<ProjectBindings>({options:[],choices:[],members:[],all_members_snapshot:null,write_fields:[]})
const schemeId=ref(props.scheme?.id), employeeId=ref(props.initialEmployee)
const audience=ref(props.initialEmployee ? 'PERSON' : 'PROJECT')
const people=computed(()=>state.value.members.map(member=>({
  value:member.employee_id,
  label:[member.name, member.employee_no && '工号 '+member.employee_no, '员工 #'+member.employee_id].filter(Boolean).join(' · '),
})))
const chosen=computed(()=>schemes.value.find(item=>item.id===schemeId.value))
// 已关联的排在前面；选其他 HR 方案仍沿用原有的项目备选及个人绑定事务。
const schemeGroups=computed(()=>{
  const linked=new Set(state.value.options.map(option=>option.scheme_id))
  return [
    {label:'本项目已关联',items:schemes.value.filter(s=>linked.has(s.id))},
    {label:'其他可选方案',items:schemes.value.filter(s=>!linked.has(s.id))},
  ].filter(group=>group.items.length)
})
const canChoosePerson=computed(()=>writable.value && state.value.write_fields.includes('employee_id') && people.value.length>0)
const writable=computed(()=>['project_id','scheme_id','audience'].every(k=>state.value.write_fields.includes(k)))
const current=computed(()=>state.value.choices.find(row=>row.employee_id===employeeId.value))
function schemeName(id:number) {
  const option=state.value.options.find(s=>s.scheme_id===id)
  return option ? boundSchemeLabel(option) : undefined
}
const api='/api/hr/scheme-bindings/'+props.projectId+'/'
async function load() {
  error.value=''; loaded.value=false
  try {
    const [bindings,available]=await Promise.all([
      readProjectBindings(props.projectId),props.scheme ? [props.scheme] : allPages<Scheme>('/api/hr/performance-schemes/'),
    ])
    state.value=bindings
    schemes.value=available.filter(s=>Number.isSafeInteger(s.id) && s.plan_name && s.basis && typeof s.rule==='object' && s.rule)
    if(audience.value==='ALL' && !bindings.all_members_snapshot) audience.value='PROJECT'
    if(audience.value==='PERSON' && !canChoosePerson.value) audience.value='PROJECT'
    if(audience.value==='PERSON' && !people.value.some(p=>p.value===employeeId.value)) employeeId.value=undefined
    loaded.value=true
  } catch(reason) {error.value=errorMessage(reason)}
}
async function save(){
  if(busy.value || !schemeId.value) return
  busy.value=true;error.value=''
  try{
    await request(api,'POST',{scheme_id:schemeId.value,audience:audience.value,...(audience.value==='PERSON'?{employee_id:employeeId.value}:{}),
      ...(audience.value==='ALL'?{member_snapshot:state.value.all_members_snapshot}:{})})
    emit('bound',schemeId.value)
    message.success(audience.value==='PROJECT'?'已关联项目':'已保存个人方案')
    await load()
  } catch(reason){
    if(reason instanceof ApiError && (reason.status===409 || reason.status===403)){
      loaded.value=false
      error.value=reason.status===409 ? '项目人员名单已变化，请重新读取并核对后再保存。' : errorMessage(reason)
    } else error.value=errorMessage(reason)
  } finally{busy.value=false}
}
onMounted(load)
</script>
<template>
  <a-alert v-if="error" type="error" :message="error" show-icon role="alert"><template #action><a-button @click="load">重新读取</a-button></template></a-alert>
  <p v-if="!loaded && !error" role="status">正在读取项目方案…</p>
  <template v-if="loaded">
    <form v-if="writable" class="binding-form" @submit.prevent="save">
      <label v-if="!scheme">绩效方案<select aria-label="绩效方案" v-model="schemeId" required :disabled="busy">
        <option :value="undefined" disabled>选择 HR 已创建的方案</option>
        <optgroup v-for="group in schemeGroups" :key="group.label" :label="group.label">
          <option v-for="s in group.items" :key="s.id" :value="s.id">{{ s.plan_name }} · #{{ s.id }}</option>
        </optgroup>
      </select></label>
      <p v-if="!scheme && chosen" class="rule" :title="ruleText(chosen,true)" aria-live="polite">方案 #{{chosen.id}} · {{bases[chosen.basis]}} · {{ruleText(chosen)}}</p>
      <label>关联范围<select aria-label="关联范围" v-model="audience" :disabled="busy"><option value="PROJECT">仅关联项目，供人员选用</option><option v-if="canChoosePerson" value="PERSON">指定人员</option><option v-if="state.all_members_snapshot" value="ALL">全部现有人员</option></select></label>
      <label v-if="audience==='PERSON'">项目人员<select aria-label="项目人员" v-model="employeeId" :disabled="busy" required><option :value="undefined" disabled>请选择人员</option><option v-for="p in people" :key="p.value" :value="p.value">{{ p.label }}</option></select></label>
      <section v-if="audience==='ALL'" class="recipients" aria-label="全员绑定名单"><h4>本次绑定 {{people.length}} 人</h4>
        <ul><li v-for="p in people" :key="p.value">{{p.label}}</li></ul><p>保存后，这些人员采用所选方案。后续加入项目的人员可单独选择。</p></section>
      <p v-if="audience==='PERSON' && current">当前个人方案为「{{ schemeName(current.scheme_id) }}」，保存后采用本次选择。</p>
      <div><a-button html-type="submit" type="primary" :loading="busy" :disabled="!chosen || (audience==='ALL' && !state.all_members_snapshot) || (audience==='PERSON' && !people.some(p=>p.value===employeeId))">保存关联</a-button></div>
    </form>
    <section class="assigned"><h3>项目备选方案</h3><p>{{ state.options.map(boundSchemeLabel).join('、') || '暂无关联方案' }}</p>
      <h3>人员已选方案</h3><p v-if="!state.choices.length">暂无个人绑定</p>
      <dl v-else><template v-for="c in state.choices" :key="c.employee_id"><dt>{{ people.find(p=>p.value===c.employee_id)?.label || '员工 #'+c.employee_id }}</dt><dd>{{ schemeName(c.scheme_id) }}</dd></template></dl>
    </section>
  </template>
</template>
<style scoped>
.binding-form{display:grid;gap:16px;padding:16px;background:var(--canvas);border-radius:8px}
.binding-form label{display:grid;gap:6px}.binding-form select{min-width:0;width:100%;min-height:36px;padding:4px 8px;border:1px solid #a6b2c3;border-radius:8px;background:var(--surface);font:inherit}
.binding-form p,.assigned p{margin:0;color:var(--muted)}.assigned h3{margin:20px 0 8px;font-size:15px}
.assigned dl{display:grid;grid-template-columns:auto 1fr;gap:8px 24px}.assigned dd{margin:0;overflow-wrap:anywhere}
.recipients h4{margin:0;font-size:14px}.recipients ul{margin:6px 0;padding-inline-start:20px;max-height:12rem;overflow:auto}
.recipients li,.rule,.assigned p{overflow-wrap:anywhere}.binding-form{min-width:0}.binding-form label{min-width:0}
@media(max-width:640px){.binding-form select,.binding-form button{min-height:44px}.assigned dl{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}
</style>
