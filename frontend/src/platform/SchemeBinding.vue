<script setup lang="ts">
/** 两个入口共用项目选择逻辑，项目备选和个人当前方案分别显示。 */
import { computed, onMounted, ref } from 'vue'
import { allPages, errorMessage, request } from './api'
import { message } from 'ant-design-vue'
type Scheme = {id:number;plan_name:string;basis?:string;rule?:unknown}
type Choice = {scheme_id:number;employee_id:number}
type Option = {scheme_id:number;plan_name:string}
type State = {options:Option[];choices:Choice[];write_fields:string[]}
const props=defineProps<{projectId:number;scheme?:Scheme;initialEmployee?:number;members?:Record<string,any>[]}>()
const busy=ref(false), error=ref(''), loaded=ref(false), schemes=ref<Scheme[]>([])
const state=ref<State>({options:[],choices:[],write_fields:[]})
const schemeId=ref(props.scheme?.id), employeeId=ref(props.initialEmployee)
const audience=ref(props.initialEmployee ? 'PERSON' : 'PROJECT')
const people=ref<{value:number;label:string}[]>([])
const writable=computed(()=>['project_id','scheme_id','audience'].every(k=>state.value.write_fields.includes(k)))
const current=computed(()=>state.value.choices.find(row=>row.employee_id===employeeId.value))
const schemeName=(id:number)=>state.value.options.find(s=>s.scheme_id===id)?.plan_name
const api='/api/hr/scheme-bindings/'+props.projectId+'/'
async function load() {
  error.value=''; loaded.value=false
  try {
    const [bindings,available,detail]=await Promise.all([
      request<State>(api),props.scheme ? [props.scheme] : allPages<Scheme>('/api/hr/performance-schemes/'),
      props.members ? {members:props.members} : request<{members:Record<string,any>[]}>('/api/pm/projects/'+props.projectId+'/'),
    ])
    state.value=bindings
    schemes.value=available.filter(s=>Number.isSafeInteger(s.id) && s.plan_name && s.basis && typeof s.rule==='object' && s.rule)
    const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
    const names=new Map<number,string>()
    for(const m of detail.members) if(Number.isSafeInteger(m.employee_id) && (!m.valid_from || m.valid_from<=today) && (!m.valid_to || m.valid_to>today))
      names.set(m.employee_id,m.employee_name || '员工 #'+m.employee_id)
    people.value=Array.from(names,([value,label])=>({value,label}))
    loaded.value=true
  } catch(reason) {error.value=errorMessage(reason)}
}
async function save(){
  if(busy.value || !schemeId.value) return
  busy.value=true;error.value=''
  try{
    await request(api,'POST',{scheme_id:schemeId.value,audience:audience.value,...(audience.value==='PERSON'?{employee_id:employeeId.value}:{})})
    message.success(audience.value==='PROJECT'?'已关联项目':'已保存个人方案')
    await load()
  } catch(reason){error.value=errorMessage(reason)} finally{busy.value=false}
}
onMounted(load)
</script>
<template>
  <a-alert v-if="error" type="error" :message="error" show-icon role="alert"><template #action><a-button @click="load">重新读取</a-button></template></a-alert>
  <p v-if="!loaded && !error" role="status">正在读取项目方案…</p>
  <template v-if="loaded">
    <form v-if="writable" class="binding-form" @submit.prevent="save">
      <label v-if="!scheme">绩效方案<select aria-label="绩效方案" v-model="schemeId" required :disabled="busy"><option :value="undefined" disabled>选择 HR 已创建的方案</option><option v-for="s in schemes" :key="s.id" :value="s.id">{{ s.plan_name }}</option></select></label>
      <label>关联范围<select aria-label="关联范围" v-model="audience" :disabled="busy"><option value="PROJECT">仅关联项目，供人员选用</option><option v-if="state.write_fields.includes('employee_id') && people.length" value="PERSON">指定人员</option><option v-if="state.write_fields.includes('employee_id') && people.length" value="ALL">全部现有人员</option></select></label>
      <label v-if="audience==='PERSON'">项目人员<select aria-label="项目人员" v-model="employeeId" :disabled="busy" required><option :value="undefined" disabled>请选择人员</option><option v-for="p in people" :key="p.value" :value="p.value">{{ p.label }}</option></select></label>
      <p v-if="audience==='ALL'">保存后将替换当前所有项目人员的个人方案，之后新加入的人员可单独选择。</p>
      <p v-if="audience==='PERSON' && current">当前个人方案为「{{ schemeName(current.scheme_id) }}」，保存后采用本次选择。</p>
      <div><a-button html-type="submit" type="primary" :loading="busy" :disabled="!schemeId || (audience==='PERSON' && !people.some(p=>p.value===employeeId))">保存关联</a-button></div>
    </form>
    <section class="assigned"><h3>项目备选方案</h3><p>{{ state.options.map(o=>o.plan_name).join('、') || '暂无关联方案' }}</p>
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
</style>
