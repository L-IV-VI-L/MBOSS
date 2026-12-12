<script setup lang="ts">
/** 工资结果只呈现后端准许的条件。姓名、部门等取计薪资料，人员资料按本次任职查询。 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { allPages, errorMessage } from './api'
const props = defineProps<{ fields: string[] }>()
const emit = defineEmits<{ apply: [values:Record<string,string>] }>()
const draft = ref<Record<string, string>>({})
const applied = ref<Record<string, string>>({})
const error = ref('')
const projects = ref<{id:number;name:string}[]>([]), projectError = ref(''), projectsBusy = ref(false)
let catalogVersion = 0
/** 可用项目沿用花名册的已授权品牌目录，支持查到历史项目。 */
async function loadProjects(allowed:boolean) {
  const token=++catalogVersion
  projects.value=[]; projectError.value=''; projectsBusy.value=allowed
  if(!allowed) return
  try {
    const rows = await allPages<{id:number;name:string}>('/api/hr/employees/filter-options/project_id/')
    if(token===catalogVersion) projects.value=rows
  } catch(cause) {if(token===catalogVersion) projectError.value=errorMessage(cause)}
  finally {if(token===catalogVersion) projectsBusy.value=false}
}
watch(()=>props.fields.includes('project_id'), allowed=>void loadProjects(allowed), {immediate:true})
onUnmounted(()=>{++catalogVersion})
// 初始及清除筛选时显示「全部」，撤权后不保留上次选择的性别。
const sex = computed({
  get: () => draft.value.sex ?? '',
  set: (value: string) => { draft.value.sex = value },
})
const items = [
  {key:'employee_name',label:'员工姓名',type:'search'}, {key:'employee_no',label:'工号',type:'search'},
  {key:'department_name',label:'计薪部门',type:'search'}, {key:'position_name',label:'计薪岗位',type:'search'},
  {key:'grade_min',label:'最低岗级',type:'number'}, {key:'grade_max',label:'最高岗级',type:'number'},
  {key:'hired_from',label:'入职起日',type:'date'}, {key:'hired_to',label:'入职止日',type:'date'},
]
const visible = computed(()=>items.filter(field=>props.fields.includes(field.key)))
watch(()=>props.fields, fields=>{
  // 撤权后清除原条件；新的选择只来自本次服务端能力。
  for(const values of [draft.value,applied.value]) {
    for(const key of Object.keys(values)) if(!fields.includes(key)) delete values[key]
  }
})
function apply(monthOnly=false) {
  const values:Record<string,string> = {...(monthOnly ? applied.value : draft.value),
    period_month:draft.value.period_month || '', end_month:draft.value.end_month || ''}
  error.value=''
  if (values.end_month && (!values.period_month || values.end_month<values.period_month)) {
    error.value='请先选择所属月份，结束月份须在所属月份或之后。'; return
  }
  if(values.hired_from && values.hired_to && values.hired_from>values.hired_to) {error.value='入职起日不能晚于入职止日。';return}
  if (String(values.grade_min ?? '') && String(values.grade_max ?? '') && Number(values.grade_min) > Number(values.grade_max)) {
    error.value = '最低岗级不能大于最高岗级。'
    return
  }
  applied.value=Object.fromEntries(Object.entries(values).filter(([key,value])=>props.fields.includes(key) && String(value).trim())
    .map(([key,value])=>[key,String(value).trim()]))
  emit('apply',{...applied.value})
}
function reset() {draft.value={};apply()}
</script>
<template>
  <form v-if="fields.length" class="payroll-filters" aria-label="工资结果筛选" @submit.prevent="apply()">
    <label v-if="fields.includes('period_month')">所属月份<input v-model="draft.period_month" type="month" @change="apply(true)" /></label>
    <label v-if="fields.includes('end_month')">结束月份<input v-model="draft.end_month" type="month" :min="draft.period_month" @change="apply(true)" /></label>
    <label v-if="fields.includes('project_id')">参与项目
      <select :value="draft.project_id || ''" :disabled="projectsBusy" @change="draft.project_id=($event.target as HTMLSelectElement).value">
        <option value="">{{projectsBusy ? '读取中…' : '全部'}}</option>
        <option v-for="project in projects" :key="project.id" :value="String(project.id)">{{project.name}} · #{{project.id}}</option>
      </select>
    </label>
    <label v-for="field in visible" :key="field.key">{{field.label}}<input v-model="draft[field.key]" :type="field.type" maxlength="128" /></label>
    <label v-if="fields.includes('sex')">性别<select v-model="sex" aria-label="性别"><option value="">全部</option><option value="M">男</option><option value="F">女</option></select></label>
    <div class="filter-buttons"><a-button class="query-action" type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button></div>
    <p v-if="projectError" role="alert">{{projectError}} <a-button size="small" @click="loadProjects(true)">重新读取项目</a-button></p>
    <p v-if="error" role="alert">{{error}}</p>
  </form>
</template>
<style scoped>
.payroll-filters{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:end;padding:0 16px 16px}
label{display:grid;gap:4px;font-size:13px;min-width:0}
input,select{width:9.5rem;max-width:100%;min-height:36px;border:1px solid #a6b2c3;border-radius:8px;padding:4px 8px;background:var(--surface);color:inherit;font:inherit}
.filter-buttons{display:flex;gap:8px}p{width:100%;margin:0;color:var(--ink)}
@media(max-width:640px){label{flex:1 1 9rem}input,select{width:100%}}
</style>
