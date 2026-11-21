<script setup lang="ts">
/** 三系统正式资源共用的列表和操作表单。字段及操作均以本次授权投影为准。 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, ApiError, errorMessage, request } from '../api'
import { session } from '../session'
import { businessResources, commandFields, commandNames, display, labels, lineFields, relations, roiPlanRoles, type Resource } from '../businessResources'
import LedgerField from '../LedgerField.vue'
import AttendanceAssignment from '../AttendanceAssignment.vue'
import RoiPlanScope from '../RoiPlanScope.vue'
import ReimbursementLines from '../ReimbursementLines.vue'
import PositionGroups from './PositionGroups.vue'
import LedgerRowActions from '../LedgerRowActions.vue'
import { catalog, type RowAction } from '../rowActions'
import { formatDateTime } from '../../shared/dateTime'
import { uploadInvoiceOriginal, openInvoiceOriginal } from '../invoiceOriginal'
import { invoiceLabels } from '../invoiceActions'
import type { Page as ApiPage } from '../../shared/types'
import type { ObjectDirective } from 'vue'

// 将焦点放在 Ant 实际横向滚动的容器，方向键使用浏览器原生滚动；Tab 可继续到达行操作。
function labelScrollRegion(element:HTMLElement,name:string) {
  const region=element.querySelector<HTMLElement>('.ant-table-content')
  if(!region) return
  region.tabIndex=0
  region.setAttribute('role','region')
  region.setAttribute('aria-label',name)
}
const vTableScroll:ObjectDirective<HTMLElement,string>={
  mounted:(element,binding)=>labelScrollRegion(element,binding.value),
  updated:(element,binding)=>labelScrollRegion(element,binding.value),
}

const props = defineProps<{ resource:Resource }>()
type Row = Record<string, any>
interface Page extends ApiPage<Row> { capabilities?:{ can_create:boolean; create_fields:string[] } }
type Choice = {value:number;label:string}
const rows = ref<Row[]>([]), total = ref(0), page = ref(1), loading = ref(false), error = ref('')
const periodMonth = ref('')
const asOf = ref('')
const employmentState = ref('current')
const isEmployee = props.resource.menu === 'hr.employee.menu.manage'
const actions = catalog[props.resource.menu] ?? {}
const isReceivable = props.resource.menu === 'finance.receivable.menu.list'
const isPosition = props.resource.menu === 'hr.position.menu.manage'
const isRoom = props.resource.menu === 'pm.room.menu.manage'
const isAttendance = props.resource.menu === 'hr.attendance_month.menu.manage'
const isRoiPlan = props.resource.menu === 'hr.roi_plan.menu.manage'
const departmentNames = ref(new Map<number, string>())
const positionGroups = ref<InstanceType<typeof PositionGroups>>()
const panel = ref<HTMLElement>()
const compact = ref(false)
let panelObserver:ResizeObserver | undefined
const allowed = ref<string[]>([]), createAllowed = ref(false)
const measurementFields: Record<string,string[]> = {
  'pm.reading.menu.manage':['gmv','ad_spend','gsv'],
  'pm.live_interval.menu.manage':['gmv','ad_spend'],
  'pm.attribution.menu.manage':['personal_gsv','personal_ad_spend'],
}
const canCreate = computed(() => createAllowed.value && props.resource.fields.length > 0 && props.resource.fields.filter(k=>!props.resource.optional.includes(k)).every(k=>allowed.value.includes(k))
  && (!measurementFields[props.resource.menu] || measurementFields[props.resource.menu].some(key=>allowed.value.includes(key)))
  && (!props.resource.fields.includes('lines') || ['amount','category_code','subcategory_code'].every(key => allowed.value.includes('line_'+key))))
const current = ref<Row>(), action = ref(''), form = ref<Row>({}), saving = ref(false), formError = ref('')
// 天、小时与场次间没有固定换算；经办人主动切换单位后，重新填写本次计薪口径。
watch(() => form.value.unit_code, (unit, previous) => {
  if (isAttendance && action.value && unit && previous && unit !== previous) {
    for (const field of ['required_units','credited_units','rest_units']) delete form.value[field]
  }
})
const detail = ref<Row>(), detailOpen = ref(false), detailError = ref(''), detailBusy = ref(false)
const choices = ref<Record<string,Choice[]>>({}), choiceBusy = ref(false)
const prefillBusy = ref(false), prefillFailed = ref(false), original = ref<File>()
const activeSpec = computed<RowAction | undefined>(() => actions[action.value])
const optional = computed(() => action.value==='create' ? props.resource.optional : activeSpec.value?.optional ?? ['refund_id'])
const writable = computed<string[]>(() => action.value==='create' ? allowed.value : current.value?.action_fields?.[action.value] ?? [])
const fields = computed(() => action.value === 'create' ? props.resource.fields.filter(k=>allowed.value.includes(k)) :
  (activeSpec.value?.fields ?? commandFields[action.value] ?? []).filter(k => writable.value.includes(k)))
const fieldLabel=(key:string)=> (props.resource.menu==='finance.invoice.menu.list' ? invoiceLabels[key] : undefined)
  ?? (isRoiPlan && key==='valid_to' ? '截止日期（不含当日）' : labels[key]) ?? key
// 直播间编号和状态是短值。给这两列保留稳定比例，名称使用其余空间并可换行。
const roomColumnWidths:Record<string,string> = {room_code:'21%',is_active:'17%'}
const columns = computed(() => props.resource.columns.filter(k=>rows.value.some(row=>Object.hasOwn(row,k))).map(k=>({
  title:fieldLabel(k), dataIndex:k, key:k, width:isRoom ? roomColumnWidths[k] : undefined,
})))
const hasDetail = props.resource.system === 'finance'
const actionColumn = computed(() => rows.value.some(r => Number.isSafeInteger(r.id) && (hasDetail || r.actions?.length)))
const tableColumnsWithActions = computed(() => actionColumn.value ? [...columns.value,{
  key:'operation',title:'操作',dataIndex:'operation',className:'ledger-operation',
  fixed:compact.value ? 'right' as const : undefined,
  width:isRoom ? '1%' : compact.value ? 84 : undefined,
}] : columns.value)
const title = computed(() => action.value === 'create' ? props.resource.createLabel : activeSpec.value?.label ?? commandNames[action.value] ?? '')
const objectLabel = (row:Row) => row.name ?? row.full_name ?? row.voucher_no ?? row.receivable_no ?? row.financial_record_key ?? row.invoice_no ?? ('#'+row.id)
function rowButtons(row:Row) {
  if (!Number.isSafeInteger(row.id)) return []
  const buttons = (row.actions as string[] ?? []).flatMap(key => {
    const label = actions[key]?.label ?? commandNames[key]
    return label ? [{key,label,danger:actions[key]?.danger}] : []
  })
  if (hasDetail && !buttons.some(b=>actions[b.key]?.detail)) buttons.unshift({key:'detail',label:'查看详情',danger:false})
  return buttons
}
async function selectAction(cmd:string,row:Row) {
  if (cmd==='detail' || actions[cmd]?.detail) return showDetail(row)
  if (cmd==='print_original') {
    try { await openInvoiceOriginal(props.resource.api+row.id+'/original/') } catch (reason) { message.error(reason instanceof Error ? reason.message : errorMessage(reason)) }
    return
  }
  open(cmd,row)
}
let generation = 0, formGeneration = 0, detailGeneration = 0, key = ''

async function load(target = page.value) {
  target = Math.max(1, target)
  const token = ++generation
  loading.value = true; error.value = ''; rows.value = []; createAllowed.value = false; total.value = 0
  try {
    const query = new URLSearchParams({ page_size: isPosition ? '100' : '20', page: String(target) })
    if (props.resource.supportsPeriodFilter && periodMonth.value) query.set('period_month', periodMonth.value)
    if (isReceivable && asOf.value) query.set('as_of', asOf.value)
    if (isEmployee && employmentState.value!=='current') query.set('employment_state',employmentState.value)
    const result = await request<Page>(props.resource.api + '?' + query)
    if (token !== generation) return
    if (isPosition) {
      // 按完整岗位目录分组，跨服务端分页的同一部门只出现一次。
      const positions = await allPages<Row>(props.resource.api, result)
      if (token !== generation) return
      const readDepartment = session.menus.some(m => m.code === 'hr.department.menu.manage')
      const names = new Map<number, string>()
      if (readDepartment && positions.some(r => Number.isSafeInteger(r.department_id))) {
        try {
          const departments = await allPages<Row>('/api/hr/departments/')
          for (const dept of departments) {
            if (Number.isSafeInteger(dept.id) && typeof dept.name === 'string' && dept.name !== '***') names.set(dept.id, dept.name)
          }
        } catch (reason) {
          // 部门目录的授权独立于岗位。没有读权时仅展示岗位响应中可见的部门编号。
          if (!(reason instanceof ApiError && reason.status === 403)) throw reason
        }
      }
      if (token !== generation) return
      departmentNames.value = names
      rows.value = positions
    } else {
      rows.value = result.results
    }
    total.value = isPosition ? rows.value.length : result.count; page.value = target
    createAllowed.value = result.capabilities?.can_create === true; allowed.value = result.capabilities?.create_fields ?? []
  } catch (reason) { if (token === generation) { error.value = errorMessage(reason); allowed.value = [] } }
  finally { if (token === generation) loading.value = false }
}

function choiceLabel(r:Row, id:number) {
  if (r.settlement_no) return r.settlement_no + ' · ' + display('business_period_month', r.business_period_month) + ' · #' + id
  const name = r.name ?? r.full_name ?? r.employee_name ?? r.financial_record_key
  const code = r.code ?? r.employee_no ?? r.client_code ?? r.project_code ?? r.room_code
  if (name) return code ? name + ' · ' + code : name + ' · #' + id
  if (r.project_id && r.room_id) return '项目 #' + r.project_id + ' · 直播间 #' + r.room_id + ' · 绑定 #' + id
  if (r.actual_start_at || r.interval_start_at || r.joined_at) return '#' + id + ' · ' + formatDateTime(r.actual_start_at || r.interval_start_at || r.joined_at)
  if (r.employee_id && r.role_code) return '员工 #' + r.employee_id + ' · ' + display('role_code',r.role_code) + ' · 成员 #' + id
  return code ?? '#' + id
}
async function loadChoices() {
  const token = ++formGeneration
  choiceBusy.value = true
  // 方案的直播间与角色由联动选择器一起读取。
  const targets = new Set(fields.value.filter(k => !(isRoiPlan && k==='project_room_id') && !(isAttendance && k==='assignment_id'))
    .map(k=>relations[k]).filter(Boolean))
  if (fields.value.includes('lines') && writable.value.includes('line_project_id')) targets.add(relations.project_id)
  const result:Record<string,Choice[]> = {}
  try {
    await Promise.all([...targets].map(async path=>{
      const resource = businessResources.find(r=>r.path === path)
      if (!resource || !session.menus.some(m=>m.code === resource.menu)) return
      try {
        const first = path === '/finance/income'
          ? await request<ApiPage<Row>>(resource.api + '?current=1&page_size=100') : undefined
        const items = await allPages<Row>(resource.api, first)
        const seen = new Set<number>()
        result[path] = items.flatMap(row=>{
          const id = row[fields.value.includes('assignment_id') && path === '/hr/employees' ? 'id' : resource.identity ?? 'id']
          if (!Number.isSafeInteger(id) || seen.has(id)) return []
          seen.add(id); return [{ value:id, label:choiceLabel(row,id) }]
        })
      } catch (reason) { if (!(reason instanceof ApiError && reason.status === 403)) throw reason }
    }))
    if (token===formGeneration) choices.value = result
  } catch (reason) { if (token===formGeneration) formError.value = errorMessage(reason) }
  finally { if (token===formGeneration) choiceBusy.value = false }
}

async function open(kind:string, row?:Row) {
  current.value = row; action.value = kind; key = crypto.randomUUID(); form.value = {}; formError.value = ''; choices.value = {}
  original.value=undefined; prefillBusy.value=false; prefillFailed.value=false
  if (kind==='create' && fields.value.includes('lines')) form.value.lines = [{ uiKey:crypto.randomUUID() }]
  if (fields.value.includes('attachment_count')) form.value.attachment_count = 0
  void loadChoices()
  const token=formGeneration
  if (!row || !(activeSpec.value?.prefill || activeSpec.value?.detailPrefill)) return
  // 只能回填本次动作获准写入的明文；脱敏值不能作为编辑输入再提交。
  prefillBusy.value=true
  try {
    const values=activeSpec.value.detailPrefill ? await request<Row>(props.resource.api+row.id+'/') : row
    if (token!==formGeneration) return
    for (const field of fields.value) {
      const val=values[field]
      if (val==null || val==='***') continue
      if(field==='lines' && Array.isArray(val)) form.value.lines=val.map(line=>({...line,uiKey:crypto.randomUUID()}))
      else if(field.endsWith('_month')) form.value[field]=String(val).slice(0,7)
      else if(field.endsWith('_at')) form.value[field]=formatDateTime(val).replace(' ','T')
      else form.value[field]=val
    }
    if(values.action_version!==undefined) current.value={...row,action_version:values.action_version}
  } catch(reason) { if(token===formGeneration) { prefillFailed.value=true; formError.value=errorMessage(reason) } }
  finally { if(token===formGeneration) prefillBusy.value=false }
}
function close() { ++formGeneration; action.value = ''; current.value = undefined; form.value = {}; choices.value = {} }

function cleaned(field:string, value:any):any {
  if (field.endsWith('_ids')) {
    const ids = Array.isArray(value) ? value : String(value).split(/[,，]/).map(v=>Number(v.trim()))
    if (!ids.length || !ids.every(id=>Number.isSafeInteger(id) && id>0)) throw new Error('编号须为正整数。')
    return ids
  }
  if (field.endsWith('_month')) return String(value) + '-01'
  if (field.endsWith('_at')) return String(value) + '+08:00'
  return typeof value === 'string' ? value.trim() : value
}
function payload() {
  const data:Row = {}
  for (const field of fields.value) {
    const value = form.value[field]
    if (value === undefined || value === null || (typeof value === 'string' && !value.trim())) {
      if (optional.value.includes(field)) continue
      throw new Error('请填写' + (activeSpec.value?.labels?.[field] ?? fieldLabel(field)) + '。')
    }
    if (field === 'lines') {
      data.lines = value.map((line:Row) => {
        for (const k of ['category_code','subcategory_code','amount']) if (!String(line[k] ?? '').trim()) throw new Error('请填写费用明细的科目及金额。')
        return Object.fromEntries(lineFields.filter(k => writable.value.includes('line_'+k) && line[k] !== undefined && line[k] !== null && line[k] !== '').map(k=>[k,cleaned(k,line[k])]))
      })
    } else data[field] = cleaned(field,value)
  }
  const measurements = measurementFields[props.resource.menu]
  if (action.value === 'create' && measurements && !measurements.some(field=>Object.hasOwn(data,field))) {
    throw new Error('请至少填写一项获准录入的经营数据。')
  }
  if (props.resource.system === 'finance') {
    data.request_key = key
    if(current.value?.action_version!==undefined) data.action_version=current.value.action_version
  }
  return data
}
async function submit() {
  if (saving.value || choiceBusy.value || prefillBusy.value || prefillFailed.value) return
  let data:Row
  try { data=payload() } catch (reason) { formError.value = reason instanceof Error ? reason.message : '请核对表单。'; return }
  saving.value=true; formError.value=''
  try {
    const url = props.resource.api + (action.value === 'create' ? '' : current.value!.id + '/' + action.value + '/')
    if(action.value==='attach_original'){
      if(!original.value) { formError.value='请选择实际发票原件。'; return }
      await uploadInvoiceOriginal(props.resource.api+current.value!.id+'/original/',original.value)
    } else {
      await request(url, 'POST', data, props.resource.system === 'pm' ? key : undefined)
    }
    close(); message.success('已保存'); await load(1)
    if (isPosition && Number.isSafeInteger(data.department_id)) positionGroups.value?.expand(data.department_id)
  } catch (reason) { formError.value=errorMessage(reason) } finally { saving.value=false }
}
const sourceParent = ref<number>()
async function showDetail(row:Row, sourceLine?:number) {
  sourceParent.value = sourceLine === undefined ? undefined : row.id
  const token=++detailGeneration
  detail.value=undefined;detailError.value='';detailOpen.value=true;detailBusy.value=true
  try {
    const params = new URLSearchParams()
    if (isReceivable && asOf.value) params.set('as_of', asOf.value)
    if (props.resource.menu === 'finance.reconciliation.menu.list' && periodMonth.value) params.set('period_month', periodMonth.value)
    const query = params.size ? '?' + params : ''
    const suffix = sourceLine === undefined ? '' : 'sources/' + sourceLine + '/'
    const result=await request<Row>(props.resource.api + row.id + '/' + suffix + query)
    if (detailGeneration===token) detail.value=result
  } catch (reason) { if (detailGeneration===token) detailError.value=errorMessage(reason) }
  finally { if (detailGeneration===token) detailBusy.value=false }
}
function tableColumns(entries:Row[]) {
  const keys = new Set(entries.flatMap(e=>Object.keys(e)))
  return [...keys].map(k=>({ key:k,dataIndex:k,title:detailLabel(k) }))
}
const internalFields = new Set(['actions','action_fields','action_version','sections','source_title','source_resource'])
const detailLabel = (key:string) => {
  const source = detail.value?.source_resource
  const sourceLabels = source ? (catalog[source+'.menu.list'] ?? catalog[source+'.menu.manage'])?.detail?.labels : undefined
  return sourceLabels?.[key] ?? actions.detail?.labels?.[key] ?? fieldLabel(key)
}
function detailValue(key:string,value:unknown) {
  if(value && typeof value==='object') return JSON.stringify(value,null,2)
  return display(key,value)
}
const detailKeys = computed(()=>Object.keys(detail.value ?? {}).filter(k=>!internalFields.has(k) && (detail.value![k]===null || typeof detail.value![k]!=='object')))
const detailTables = computed(()=> {
  const record=detail.value ?? {}
  const sections=Object.entries(record).filter(([key,val])=>!internalFields.has(key)&&Array.isArray(val)).map(([key,rows])=>({title:detailLabel(key),rows:rows as Row[]}))
  return [...sections,...(Array.isArray(record.sections) ? record.sections : [])] as {title:string;rows:Row[]}[]
})
function refreshOnFocus() {
  if (document.visibilityState!=='visible') return
  if (detailOpen.value) { ++detailGeneration;detailOpen.value=false;detail.value=undefined }
  void load()
}
function changeFilter(event: Event, kind: 'period' | 'asOf') {
  const value = (event.target as HTMLInputElement).value
  if (kind === 'period') periodMonth.value = value
  else asOf.value = value
  void load(1)
}
onMounted(()=>{
  // 同样的浏览器宽度下，侧栏收起/展开会改变台账可用空间。
  panelObserver=new ResizeObserver(([entry])=>{compact.value=entry.contentRect.width<=720})
  if(panel.value) panelObserver.observe(panel.value)
  void load()
  window.addEventListener('focus',refreshOnFocus)
})
onUnmounted(()=>{ panelObserver?.disconnect(); ++generation; ++formGeneration; ++detailGeneration; window.removeEventListener('focus',refreshOnFocus) })
</script>
<template>
  <div class="page-heading"><h1>{{ resource.name }}</h1><a-button v-if="canCreate" type="primary" @click="open('create')">{{ resource.createLabel }}</a-button></div>
  <a-alert v-if="error" :message="error" class="form-alert" type="error" show-icon role="alert" />
  <section ref="panel" class="panel table-panel ledger-panel" :class="{'compact-ledger':compact}"><div class="table-toolbar"><h2>{{ isPosition ? '部门岗位' : '记录' }} <span class="count-badge">{{ total }}</span></h2>
    <div class="ledger-filters"><label v-if="resource.supportsPeriodFilter">所属月份 <input type="month" :value="periodMonth" @change="changeFilter($event,'period')"></label>
      <label v-if="isEmployee">任职状态 <select v-model="employmentState" @change="load(1)"><option value="current">在职</option><option value="left">已离职</option></select></label>
      <label v-if="isReceivable">截至日期（留空取今天） <input type="date" :value="asOf" @change="changeFilter($event,'asOf')"></label><a-button :loading="loading" @click="load()">刷新</a-button></div></div>
    <PositionGroups v-if="isPosition" ref="positionGroups" :rows="rows" :names="departmentNames" :loading="loading" :failed="!!error">
      <template #actions="{row}"><LedgerRowActions :buttons="rowButtons(row)" :compact="compact" @select="cmd=>selectAction(cmd,row)" /></template>
    </PositionGroups>
    <a-table v-else v-table-scroll="resource.name+'表格'" :columns="tableColumnsWithActions"
      :class="{'room-table':isRoom}" :table-layout="isRoom ? 'auto' : undefined"
      :data-source="rows" :pagination="false" :row-key="(row:Row) => row.id ?? rows.indexOf(row)" :loading="loading" :scroll="{x:isRoom ? '100%' : 'max-content'}">
      <template #bodyCell="{column,record}">
        <LedgerRowActions v-if="column.key==='operation'" :buttons="rowButtons(record)" :compact="compact" @select="cmd=>selectAction(cmd,record)" />
        <span v-else class="ledger-cell">{{ isRoiPlan && column.key==='role_code' ? roiPlanRoles[record.role_code] ?? display(column.key,record[column.key]) : display(column.key,record[column.key]) }}</span>
      </template>
    </a-table><div v-if="!isPosition && total > 20" class="pagination"><a-pagination :simple="compact" :current="page" :total="total" :page-size="20" :show-size-changer="false" @change="load" /></div>
  </section>
  <a-modal :open="!!action" :title="title" :width="690" :mask-closable="false" :keyboard="!saving" :closable="!saving" :cancel-button-props="{disabled:saving}" ok-text="提交" cancel-text="取消"
    :confirm-loading="saving" :ok-button-props="{ disabled:choiceBusy || prefillBusy || prefillFailed, danger:activeSpec?.danger }" @ok="submit" @cancel="close">
    <a-alert v-if="formError" :message="formError" class="form-alert" type="error" show-icon role="alert" />
    <p v-if="current">当前记录 · {{ objectLabel(current) }}</p>
    <p v-if="activeSpec?.confirm">{{ activeSpec.confirm }}</p>
    <label v-if="action==='attach_original'" class="invoice-upload">发票原件 <input type="file" accept=".pdf,.png,.jpg,.jpeg" @change="original=($event.target as HTMLInputElement).files?.[0]"></label>
    <p v-if="action === 'create' && resource.menu === 'pm.reading.menu.manage'">GMV、广告消耗和 GSV 至少填写一项。</p>
    <a-form layout="vertical" @submit.prevent="submit">
      <div class="form-grid"><template v-for="field in fields" :key="field">
        <AttendanceAssignment v-if="isAttendance && field==='assignment_id' && action" v-model="form.assignment_id" :month="form.period_month" :disabled="saving" />
        <RoiPlanScope v-else-if="isRoiPlan && field==='project_room_id' && action" v-model:room-id="form.project_room_id" v-model:role="form.role_code"
          :valid-from="form.valid_from" :valid-to="form.valid_to" :disabled="saving" />
        <LedgerField v-else-if="field!=='lines' && !(isRoiPlan && field==='role_code')" v-model="form[field]" :input-id="'business-'+field" :field="field" :label="activeSpec?.labels?.[field] ?? fieldLabel(field)" :field-options="activeSpec?.options?.[field]" :choices="choices[relations[field]]" :disabled="choiceBusy || prefillBusy || saving" :required="!optional.includes(field)" />
      </template></div>
      <template v-if="fields.includes('lines')">
        <p v-if="prefillBusy || choiceBusy" role="status">正在读取费用明细…</p>
        <div v-else-if="!prefillFailed" :inert="saving"><ReimbursementLines v-model="form.lines" :projects="choices[relations.project_id]" :allowed="writable" /></div>
      </template>
    </a-form>
  </a-modal>
  <a-drawer :open="detailOpen" :title="detail?.source_title ?? (resource.name+'详情')" :width="'min(720px, 100vw)'" @close="detailOpen=false">
    <a-button v-if="sourceParent" type="link" @click="showDetail({id:sourceParent})">返回月结版本</a-button>
    <p v-if="isReceivable">截至{{ asOf || '今天' }}</p>
    <a-alert v-if="detailError" :message="detailError" type="error" show-icon /><a-spin :spinning="detailBusy"><template v-if="detail">
      <dl class="record-fields"><template v-for="field in detailKeys" :key="field"><dt>{{ detailLabel(field) }}</dt><dd>{{ detailValue(field,detail[field]) }}</dd></template></dl>
      <section v-for="section in detailTables" :key="section.title">
        <h3>{{ section.title }}</h3>
        <a-table v-table-scroll="section.title+'表格'" size="small" :columns="tableColumns(section.rows)" :data-source="section.rows" :pagination="false" :row-key="(row:Row)=>row.id ?? section.rows.indexOf(row)" :scroll="{x:'max-content'}">
          <template #bodyCell="{column,record}">
            <a-button v-if="resource.menu==='pm.month_result.menu.manage' && column.key==='open_source' && Number.isSafeInteger(record.open_source) && detail && Number.isSafeInteger(detail.id)" type="link"
              @click="showDetail(detail,record.open_source)">打开原始依据</a-button>
            <a-button v-else-if="resource.menu==='pm.month_result.menu.manage' && section.title==='历次确认版本' && column.key==='revision_no' && Number.isSafeInteger(record.id)" type="link"
              :aria-label="'查看月结版本 '+record.revision_no" @click="showDetail(record)">查看版本 {{record.revision_no}}</a-button>
            <details v-else-if="column.key==='snapshot' && record.snapshot"><summary>查看当时单据</summary>
              <dl class="record-fields"><template v-for="(value,key) in record.snapshot" :key="key">
                <dt v-if="key!=='lines'">{{ detailLabel(String(key)) }}</dt><dd v-if="key!=='lines'">{{ detailValue(String(key),value) }}</dd>
              </template></dl>
              <div v-for="(line,i) in record.snapshot.lines" :key="i"><strong>费用明细 {{Number(i)+1}}</strong>
                <dl class="record-fields"><template v-for="(value,key) in line" :key="key"><dt>{{detailLabel(String(key))}}</dt><dd>{{detailValue(String(key),value)}}</dd></template></dl>
              </div>
            </details>
            <template v-else>{{ detailValue(column.key,record[column.key]) }}</template>
          </template>
        </a-table>
      </section>
    </template></a-spin>
  </a-drawer>
</template>
<style scoped>
.record-fields {display:grid;grid-template-columns:fit-content(42%) minmax(0,1fr);gap:12px clamp(8px,3vw,24px);overflow-wrap:anywhere}
.record-fields dt {color:var(--muted)}
.record-fields dd {margin:0}
details[open] {inline-size:min(65vw,26rem);white-space:normal}
.invoice-upload input {max-inline-size:100%}
.ledger-filters {display:flex;flex-wrap:wrap;align-items:center;gap:10px;max-width:100%}
.ledger-filters label {display:flex;flex-wrap:wrap;align-items:center;gap:6px;max-width:100%}
.ledger-filters :is(input,select) {border:1px solid var(--line);border-radius:6px;padding:4px 6px;color:inherit;background:var(--surface);font:inherit;max-width:100%}
.compact-ledger .table-toolbar {flex-wrap:wrap;padding:12px;gap:8px 14px}
.compact-ledger .ledger-filters :is(input,select,button) {min-height:40px}
.compact-ledger .ledger-cell {display:inline-block;max-inline-size:min(65vw,25rem);overflow-wrap:anywhere;vertical-align:middle}
.compact-ledger :deep(.ledger-operation) {padding-inline:6px}
/* 以本行获准操作的实际文字决定列宽，表头和按钮靠右对齐。 */
.room-table :deep(.ant-table-thead th) {white-space:nowrap}
.room-table :deep(.ledger-operation) {text-align:end;white-space:nowrap}
.room-table :deep(.row-actions) {inline-size:max-content;margin-inline-start:auto}
.room-table .ledger-cell {overflow-wrap:anywhere}
.compact-ledger .room-table :deep(.ant-table-cell) {padding-inline:clamp(4px,1.25vw,12px)}
.compact-ledger .room-table .ledger-cell {display:inline}
:deep(.ant-table-content:focus-visible) {outline:2px solid var(--primary);outline-offset:-2px}
</style>
