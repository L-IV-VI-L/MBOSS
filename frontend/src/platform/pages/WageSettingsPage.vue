<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { AutoComplete } from 'ant-design-vue'
import type { Page } from '../../shared/types'
import { allPages, errorMessage, request } from '../api'
import RosterWages from '../RosterWages.vue'
import RosterSocialBills from '../RosterSocialBills.vue'
import LedgerRowActions from '../LedgerRowActions.vue'

type Option = {id:number; name:string}
type Row = {id:number; full_name?:string; employee_no?:string; department_id?:number|null; can_view_social_bill:boolean;
  position_name?:string|null; position_grade_level?:number|null; standard:{version:number; start:string; amount:string}|null}
type Rights = {employee_name:boolean;department_id:boolean;position_name:boolean;grade:boolean}
type Result = Page<Row> & {as_of:string; filters:Rights}

const empty = () => ({employee_name:'',department_id:'',position_name:'',position_match:'',grade_min:'',grade_max:''})
const draft = ref(empty()), applied = ref(empty()), result = ref<Result>(), rights = ref<Rights>()
const departments = ref<Option[]>([]), positions = ref<string[]>([])
const page = ref(1), loading = ref(false), error = ref(''), catalogError = ref(''), rangeError = ref('')
const positionOptions = computed(()=>positions.value.map(value=>({value})))
const namesError = ref('')
const panel = ref<HTMLElement>(), compact = ref(false)
const selected = ref<{row:Row; kind:string}>()
let observer:ResizeObserver | undefined
const wageAction = {key:'wage',label:'查看工资标准'}
const billAction = {key:'social',label:'查看社保账单'}
const pageSize = 20
let version = 0, catalogVersion = 0, namesVersion = 0
const fieldNames = {full_name:'姓名',employee_no:'工号',department_id:'部门',position_name:'岗位',position_grade_level:'岗级'}
const departmentNames = computed(() => new Map(departments.value.map(dept => [dept.id,dept.name])))
const columns = computed(() => [
  ...Object.entries(fieldNames).filter(([key]) => result.value?.results.some(row => Object.hasOwn(row,key)))
    .map(([key,title]) => ({key,title,dataIndex:key})),
  {key:'amount',title:'标准合计（元）',align:'right' as const},{key:'start',title:'生效日'},
  {key:'actions',title:'操作',fixed:compact.value ? 'right' as const : undefined,width:compact.value ? 80 : undefined},
])
async function readDepartments(allowed:Rights) {
  const token = ++catalogVersion
  catalogError.value = ''
  try {
    const rows = allowed.department_id ? await allPages<Option>('/api/hr/employees/filter-options/department_id/') : []
    if(token === catalogVersion) departments.value = rows
  } catch(cause) {
    if(token === catalogVersion) { departments.value = []; catalogError.value = errorMessage(cause) }
  }
}
async function readPositions() {
  const token = ++namesVersion
  positions.value = []; namesError.value = ''
  if(!rights.value?.position_name) return
  const path = '/api/hr/wage-settings/position-names/'
  const query = new URLSearchParams({page_size:'100'})
  if(rights.value.department_id && draft.value.department_id) query.set('department_id',draft.value.department_id)
  try {
    const first = await request<Page<string>>(path+'?'+query)
    const names = await allPages<string>(path,first)
    if(token === namesVersion) positions.value = names
  } catch(cause) {
    if(token === namesVersion) namesError.value = errorMessage(cause)
  }
}
watch([()=>rights.value?.position_name,()=>rights.value?.department_id,()=>draft.value.department_id],readPositions)
async function load(number=1) {
  const token = ++version
  loading.value = true; error.value = ''; result.value = undefined
  const query = new URLSearchParams({page:String(number),page_size:String(pageSize)})
  for(const [key,value] of Object.entries(applied.value)) {
    if(value.trim()) query.set(key,key==='position_name' && applied.value.position_match==='exact' ? value : value.trim())
  }
  try {
    const data = await request<Result>('/api/hr/wage-settings/?'+query)
    if(token !== version) return
    const changed = JSON.stringify(rights.value) !== JSON.stringify(data.filters)
    result.value = data; rights.value = data.filters; page.value = number
    if(changed) void readDepartments(data.filters)
  } catch(cause) {
    if(token === version){
      rights.value = undefined;departments.value = [];positions.value = [];catalogError.value='';++catalogVersion
      error.value = errorMessage(cause)
    }
  } finally {if(token === version) loading.value = false}
}
function setPosition(value:unknown, selected = false) {
  const name = String(value ?? '')
  if(selected) draft.value.position_match = 'exact'
  else if(name !== draft.value.position_name) draft.value.position_match = ''
  draft.value.position_name = name
}
function submit() {
  const {grade_min,grade_max} = draft.value
  rangeError.value = grade_min && grade_max && Number(grade_min)>Number(grade_max) ? '最低岗级不能高于最高岗级。' : ''
  if(rangeError.value) return
  applied.value = {...draft.value}
  void load()
}
function reset() {draft.value = empty();submit()}
onMounted(() => {
  // 以表格可用宽度决定是否收合操作，包括桌面侧栏占用的空间。
  observer = new ResizeObserver(([entry])=>{compact.value = entry.contentRect.width <= 720})
  if(panel.value) observer.observe(panel.value)
  void load()
})
onUnmounted(() => {observer?.disconnect();++version;++catalogVersion;++namesVersion})
</script>
<template>
  <section aria-labelledby="wage-settings-title">
    <div class="page-heading"><h1 id="wage-settings-title">薪资设置</h1></div>
    <div ref="panel" class="panel">
      <form v-if="rights" class="filters" aria-label="薪资设置筛选" @submit.prevent="submit">
        <label v-if="rights.employee_name">员工姓名<input v-model="draft.employee_name" type="search" maxlength="128" /></label>
        <label v-if="rights.department_id">部门<select v-model="draft.department_id">
          <option value="">全部部门</option><option v-for="d in departments" :key="d.id" :value="String(d.id)">{{d.name}}</option>
        </select></label>
        <!-- Edge 的搜索框默认用 Escape 清空内容，这里仅关闭候选，保留经办人输入的查询词。 -->
        <div v-if="rights.position_name" class="position-field" @keydown.esc.capture.prevent>
          <label id="wage-position-label" for="wage-settings-position">岗位</label>
          <AutoComplete id="wage-settings-position" aria-labelledby="wage-position-label" :value="draft.position_name" class="position-input"
            @update:value="setPosition($event)" @select="setPosition($event,true)"
            :options="positionOptions" :filter-option="true" option-filter-prop="value">
            <a-input type="text" :maxlength="128" aria-labelledby="wage-position-label" placeholder="选择岗位或输入关键词" />
          </AutoComplete>
        </div>
        <label v-if="rights.grade">最低岗级<input v-model="draft.grade_min" type="text" inputmode="text" pattern="-?[0-9]+" maxlength="11" /></label>
        <label v-if="rights.grade">最高岗级<input v-model="draft.grade_max" type="text" inputmode="text" pattern="-?[0-9]+" maxlength="11" /></label>
        <div class="buttons"><a-button class="query-action" type="primary" html-type="submit">查询</a-button><a-button @click="reset">清除筛选</a-button></div>
      </form>
      <p v-if="rangeError" role="alert">{{rangeError}}</p>
      <p v-if="catalogError && rights" role="alert">部门加载失败。{{catalogError}} <a-button @click="readDepartments(rights)">重读部门</a-button></p>
      <p v-if="namesError && rights?.position_name" role="alert">岗位建议加载失败，可输入关键词查询。{{namesError}} <a-button @click="readPositions">重读岗位</a-button></p>
      <p v-if="error" role="alert">{{error}} <a-button @click="reset">重新查询全部</a-button></p>
      <p v-else-if="loading" role="status">正在读取工资标准…</p>
      <template v-else-if="result">
        <p class="basis">{{result.as_of}} 在职人员 · 标准合计为当日已确认的工资和补贴，尚未折算出勤。</p>
        <p v-if="!result.count">当前条件下暂无可查看的在职人员。</p>
        <template v-else>
          <a-table v-table-scroll="'薪资设置表格'" row-key="id" :columns="columns" :data-source="result.results"
            :pagination="false" :scroll="{x:'max-content'}">
            <template #bodyCell="{column,record,text}">
              <template v-if="column.key==='department_id'">{{departmentNames.get(text) ?? (text ? '#'+text : '—')}}</template>
              <template v-else-if="column.key==='amount'">{{record.standard?.amount ?? '暂无可见标准'}}</template>
              <template v-else-if="column.key==='start'">{{record.standard?.start ?? '—'}}</template>
              <LedgerRowActions v-else-if="column.key==='actions'" :compact="compact"
                :buttons="record.can_view_social_bill ? [wageAction,billAction] : [wageAction]"
                @select="kind=>selected={row:record,kind}" />
              <template v-else>{{text ?? '—'}}</template>
            </template>
          </a-table>
          <a-pagination v-if="result.count>pageSize" :current="page" :total="result.count" :page-size="pageSize"
            :show-size-changer="false" @change="load" />
        </template>
      </template>
    </div>
    <RosterWages v-if="selected?.kind==='wage'" open-on-mount :assignment="selected.row.id"
      :employee="selected.row.full_name || '本次任用'" @closed="selected=undefined" @changed="load(page)" />
    <RosterSocialBills v-if="selected?.kind==='social'" open-on-mount :assignment="selected.row.id"
      :employee="selected.row.full_name || '本次任用'" @closed="selected=undefined" />
  </section>
</template>
<style scoped>
.panel{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:16px;min-width:0}
.filters,.buttons{display:flex;flex-wrap:wrap;gap:12px;align-items:end}
.filters label,.position-field{display:grid;gap:4px;min-width:0}
.filters input,.filters select{font:inherit;color:inherit;background:var(--surface);width:10rem;max-width:100%;height:36px;padding:4px 8px;border:1px solid #a6b2c3;border-radius:8px}
.position-input{width:10rem;max-width:100%}.filters input[pattern]{width:6rem}.basis{margin:16px 0;color:var(--muted)}.ant-pagination{margin-top:12px}
@media(max-width:640px){.filters label,.position-field{flex:1 1 9rem}.filters input,.filters select,.filters input[pattern],.position-input{width:100%}}
</style>
