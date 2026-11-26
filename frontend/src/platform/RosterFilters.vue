<script setup lang="ts">
/** 可见条件跟随服务端字段授权，只有点击查询后才改变台账和分页。 */
import { onMounted, onUnmounted, ref } from 'vue'
import { allPages, errorMessage, request } from './api'
type Item = {id:number; name:string}
type CatalogKey = 'department_id'|'position_id'|'project_id'
type Access = {search:boolean;grade:boolean;hired:boolean;left:boolean;age:boolean;sex:boolean}
type Options = Partial<Record<CatalogKey,Item[]>> & Access
const catalogs: {key:CatalogKey; label:string}[] = [
  {key:'department_id',label:'部门'},{key:'position_id',label:'岗位'},{key:'project_id',label:'项目'},
]
const emit = defineEmits<{apply:[filters:Record<string,string>]}>()
const defaults = {department_id:'',position_id:'',project_id:'',employment_state:'',sex:''}
const options = ref<Options>(), draft = ref<Record<string,string>>({...defaults}), error = ref('')
let revision = 0
async function load() {
  const token = ++revision
  try {
    const prefix = '/api/hr/employees/filter-options/'
    const access = await request<Access & Partial<Record<CatalogKey,boolean>>>(prefix)
    const lists = await Promise.all(catalogs.filter(item=>access[item.key]).map(async item=>{
      const rows = await allPages<Item>(prefix+item.key+'/')
      const counts = new Map<string,number>()
      for (const row of rows) counts.set(row.name,(counts.get(row.name) ?? 0)+1)
      return [item.key,rows.map(row=>({...row,name:counts.get(row.name)!>1 ? row.name+'（#'+row.id+'）' : row.name}))] as const
    }))
    if (token===revision) {
      options.value={search:access.search,grade:access.grade,hired:access.hired,left:access.left,age:access.age,sex:access.sex,...Object.fromEntries(lists)}
      error.value=''
    }
  } catch (cause) { if(token===revision) {options.value=undefined;error.value=errorMessage(cause)} }
}
function apply() {
  const values = Object.fromEntries(Object.entries(draft.value).map(([k,v])=>[k,String(v).trim()]).filter(([,v])=>v))
  error.value=''
  if (values.hired_from && values.hired_to && values.hired_from>values.hired_to) {error.value='入职开始日不能晚于结束日。';return}
  if (values.grade_min && values.grade_max && Number(values.grade_min)>Number(values.grade_max)) {error.value='最低岗级不能大于最高岗级。';return}
  if (values.age_min && values.age_max && Number(values.age_min)>Number(values.age_max)) {error.value='最小年龄不能大于最大年龄。';return}
  emit('apply',values)
}
function reset() {draft.value={...defaults};error.value='';emit('apply',{})}
onMounted(()=>{void load();window.addEventListener('focus',load)})
onUnmounted(()=>{++revision;window.removeEventListener('focus',load)})
</script>
<template>
  <form v-if="options" class="roster-search" aria-label="花名册筛选" @submit.prevent="apply">
    <label v-if="options.search">姓名或工号<input v-model="draft.search" type="search" maxlength="128" /></label>
    <template v-for="catalog in catalogs" :key="catalog.key">
      <label v-if="options[catalog.key]">{{catalog.label}}
        <select v-model="draft[catalog.key]" :aria-label="catalog.label"><option value="">全部</option>
          <option v-for="item in options[catalog.key]" :key="item.id" :value="String(item.id)">{{item.name}}</option>
        </select>
      </label>
    </template>
    <label v-if="options.left || options.hired">任职状态<select v-model="draft.employment_state" aria-label="任职状态">
      <option value="">在职</option><option v-if="options.hired" value="pending">待入职</option><option v-if="options.left" value="left">已离职</option>
    </select></label>
    <template v-if="options.grade"><label>最低岗级<input v-model="draft.grade_min" type="number" step="1"></label><label>最高岗级<input v-model="draft.grade_max" type="number" step="1"></label></template>
    <template v-if="options.hired"><label>入职起日<input v-model="draft.hired_from" type="date"></label><label>入职止日<input v-model="draft.hired_to" type="date"></label></template>
    <template v-if="options.age">
      <label>最小年龄（周岁）<input v-model="draft.age_min" type="number" step="1" min="0" max="9999"></label>
      <label>最大年龄（周岁）<input v-model="draft.age_max" type="number" step="1" min="0" max="9999"></label>
    </template>
    <label v-if="options.sex">性别<select v-model="draft.sex" aria-label="性别"><option value="">全部</option><option value="M">男</option><option value="F">女</option></select></label>
    <div class="buttons"><a-button type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button></div>
  </form>
  <p v-if="error" role="alert">{{error}}</p>
</template>
<style scoped>
.roster-search{display:flex;flex-wrap:wrap;align-items:end;gap:10px 16px;padding:0 16px 16px}
label{display:grid;gap:4px;font-size:13px;min-width:0}
input,select{max-width:100%;min-height:34px;border:1px solid var(--line);border-radius:6px;background:var(--surface);padding:4px 8px;font:inherit;color:inherit}
input[type=number]{width:7rem}.buttons{display:flex;gap:8px}p{padding-inline:16px;color:var(--muted)}
@media(max-width:640px){.roster-search label{flex:1 1 9rem}.roster-search :is(input,select){width:100%}}
</style>
