<script setup lang="ts">
/** 可见条件跟随服务端字段授权，只有点击查询后才改变台账和分页。 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import type { Page } from '../shared/types'
import { useLatestQuery } from './search'
import { allPages, errorMessage, readQuery } from './api'
type Item = {id:number; name:string}
type CatalogKey = 'department_id'|'position_id'|'project_id'
type Access = {position_name:boolean;search:boolean;grade:boolean;hired:boolean;left:boolean;age:boolean;sex:boolean}
type Options = Partial<Record<CatalogKey,Item[]>> & Access
const catalogs: {key:CatalogKey; label:string}[] = [
  {key:'department_id',label:'部门'},{key:'position_id',label:'岗位'},{key:'project_id',label:'项目'},
]
const emit = defineEmits<{apply:[filters:Record<string,string>]}>()
const defaults = {department_id:'',position_id:'',project_id:'',employment_state:'',sex:''}
const options = ref<Options>(), draft = ref<Record<string,string>>({...defaults}), error = ref('')
// 手机首屏用于查人；收起次要条件时继续显示已填数量，查询仍采用完整草稿。
const moreFilters=ref(false)
const extraCount=computed(()=>Object.entries(draft.value).filter(([key,value])=>key!=='department_id' && key!=='search' && value).length)
const prefix = '/api/hr/employees/filter-options/'
const positionNames = ref<string[]>([]), namesError = ref('')
const catalogsQuery = useLatestQuery(), namesQuery = useLatestQuery()
let revision = 0, namesRevision = 0
function clearName() {
  if (draft.value.position_id.startsWith('name:')) draft.value.position_id = ''
}
async function loadNames(resetSelection = false) {
  const token = ++namesRevision
  const signal = namesQuery.begin()
  if (resetSelection) {
    positionNames.value = []
    clearName()
  }
  namesError.value = ''
  if (!options.value?.position_name) return
  const params = new URLSearchParams({page_size:'100',employment_state:draft.value.employment_state || 'current'})
  if (draft.value.department_id) params.set('department_id',draft.value.department_id)
  const path = prefix+'position-names/'
  try {
    const first = await readQuery<Page<string>>(path+'?'+params,signal)
    const rows = await allPages<string>(path,first,signal)
    if (token!==namesRevision) return
    positionNames.value = rows
    const selection = draft.value.position_id
    if (selection.startsWith('name:') && !rows.includes(selection.slice(5))) clearName()
  } catch (cause) {
    if (token!==namesRevision) return
    positionNames.value = []
    clearName()
    namesError.value = errorMessage(cause)
  }
}
watch([()=>draft.value.employment_state,()=>draft.value.department_id],()=>void loadNames(true),{flush:'sync'})
async function load() {
  const token = ++revision
  const signal = catalogsQuery.begin()
  try {
    const access = await readQuery<Access & Partial<Record<CatalogKey,boolean>>>(prefix,signal)
    const lists = await Promise.all(catalogs.filter(item=>access[item.key]).map(async item=>{
      const rows = await allPages<Item>(prefix+item.key+'/',undefined,signal)
      const counts = new Map<string,number>()
      for (const row of rows) counts.set(row.name,(counts.get(row.name) ?? 0)+1)
      return [item.key,rows.map(row=>({...row,name:counts.get(row.name)!>1 ? row.name+'（#'+row.id+'）' : row.name}))] as const
    }))
    if (token===revision) {
      options.value={position_name:access.position_name,search:access.search,grade:access.grade,hired:access.hired,left:access.left,age:access.age,sex:access.sex,...Object.fromEntries(lists)}
      if (!access.department_id) draft.value.department_id=''
      if (!access.position_id && !draft.value.position_id.startsWith('name:')) draft.value.position_id=''
      error.value=''
      void loadNames(!access.position_name)
    }
  } catch (cause) { if(token===revision) {options.value=undefined;void loadNames(true);error.value=errorMessage(cause)} }
}
function apply() {
  const values = Object.fromEntries(Object.entries(draft.value).map(([k,v])=>[k,String(v).trim()]).filter(([,v])=>v))
  if (draft.value.position_id.startsWith('name:')) {
    values.position_name = draft.value.position_id.slice(5)
    delete values.position_id
  }
  error.value=''
  if (values.hired_from && values.hired_to && values.hired_from>values.hired_to) {error.value='入职开始日不能晚于结束日。';return}
  if (values.grade_min && values.grade_max && Number(values.grade_min)>Number(values.grade_max)) {error.value='最低岗级不能大于最高岗级。';return}
  if (values.age_min && values.age_max && Number(values.age_min)>Number(values.age_max)) {error.value='最小年龄不能大于最大年龄。';return}
  emit('apply',values)
}
function reset() {draft.value={...defaults};error.value='';emit('apply',{})}
onMounted(()=>{void load();window.addEventListener('focus',load)})
onUnmounted(()=>{++revision;++namesRevision;window.removeEventListener('focus',load)})
</script>
<template>
  <form v-if="options" class="roster-search" :class="{'more-open':moreFilters}" aria-label="花名册筛选" @invalid.capture="moreFilters=true" @submit.prevent="apply">
    <label v-if="options.search">姓名或工号<input v-model="draft.search" type="search" maxlength="128" /></label>
    <template v-for="catalog in catalogs" :key="catalog.key">
      <label v-if="options[catalog.key] || (catalog.key==='position_id' && options.position_name)" :class="{'secondary-filter':catalog.key!=='department_id'}">{{catalog.label}}
        <select v-model="draft[catalog.key]" :aria-label="catalog.label" @focus="catalog.key==='position_id' && loadNames()"><option value="">全部</option>
          <template v-if="catalog.key==='position_id'">
            <optgroup v-if="positionNames.length" label="任职记录中的岗位">
              <option v-for="name in positionNames" :key="name" :value="'name:'+name">{{name}}</option>
            </optgroup>
            <optgroup v-if="options.position_id?.length" label="岗位目录">
              <option v-for="item in options.position_id" :key="item.id" :value="String(item.id)">{{item.name}}</option>
            </optgroup>
          </template>
          <template v-else>
            <option v-for="item in options[catalog.key]" :key="item.id" :value="String(item.id)">{{item.name}}</option>
          </template>
        </select>
      </label>
    </template>
    <button v-if="options.position_id || options.position_name || options.project_id || options.left || options.hired || options.grade || options.age || options.sex"
      type="button" class="more-roster-filters" :aria-expanded="moreFilters" @click="moreFilters=!moreFilters">
      {{moreFilters?'收起筛选':'更多筛选'}}<template v-if="extraCount">（已选 {{extraCount}}）</template>
    </button>
    <div class="secondary-fields"><label v-if="options.left || options.hired" class="employment-filter">任职状态<select v-model="draft.employment_state" aria-label="任职状态">
      <option value="">在职</option><option v-if="options.hired" value="pending">待入职</option><option v-if="options.left" value="left">已离职</option>
    </select></label>
    <template v-if="options.grade"><label>最低岗级<input v-model="draft.grade_min" type="number" step="1"></label><label>最高岗级<input v-model="draft.grade_max" type="number" step="1"></label></template>
    <template v-if="options.hired"><label>入职起日<input v-model="draft.hired_from" type="date"></label><label>入职止日<input v-model="draft.hired_to" type="date"></label></template>
    <template v-if="options.age">
      <label>最小年龄（周岁）<input v-model="draft.age_min" type="number" step="1" min="0" max="9999"></label>
      <label>最大年龄（周岁）<input v-model="draft.age_max" type="number" step="1" min="0" max="9999"></label>
    </template>
    <label v-if="options.sex">性别<select v-model="draft.sex" aria-label="性别"><option value="">全部</option><option value="M">男</option><option value="F">女</option></select></label></div>
    <div class="buttons"><a-button class="query-action" type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button></div>
  </form>
  <p v-if="namesError" role="alert">任职岗位名称加载失败。{{namesError}} <a-button size="small" @click="loadNames()">重试</a-button></p>
  <p v-if="error" role="alert">{{error}}</p>
</template>
<style scoped>
.roster-search{display:flex;flex-wrap:wrap;align-items:end;gap:10px 16px;padding:0 16px 16px}
label{display:grid;gap:4px;font-size:13px;min-width:0}
input,select{max-width:100%;min-height:34px;border:1px solid var(--line);border-radius:6px;background:var(--surface);padding:4px 8px;font:inherit;color:inherit}
input[type=number]{width:7rem}.buttons{display:flex;gap:8px}p{padding-inline:16px;color:var(--muted)}
@media(max-width:640px){.roster-search label{flex:1 1 9rem}.roster-search :is(input,select){width:100%}}
.secondary-fields { display:contents; }
.more-roster-filters { display:none; }
@media(max-width:760px){
  .roster-search:not(.more-open) .secondary-fields,.roster-search:not(.more-open) .secondary-filter { display:none; }
  .more-roster-filters { display:inline-flex; align-items:center; justify-content:flex-start; min-height:var(--el-component-size); padding:0; border:0; background:transparent; color:var(--el-color-primary-dark-2); font:inherit; cursor:pointer; }
}
</style>
