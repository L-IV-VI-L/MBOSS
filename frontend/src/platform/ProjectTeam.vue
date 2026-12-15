<script setup lang="ts">
/** 从当前项目办理人员及角色方案；来源菜单、字段与目标写权分别控制入口。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, ApiError, errorMessage, request } from './api'
import { boundSchemeLabel, readProjectBindings } from './schemeBindings'
import { display, roomMemberRoles } from './businessResources'
import UiIcon from '../shared/UiIcon.vue'
import LedgerField from './LedgerField.vue'
import SchemeBinding from './SchemeBinding.vue'
import ProjectPayReview from './ProjectPayReview.vue'
import ProjectManagement from './ProjectManagement.vue'
import ProjectIncomePlan from './ProjectIncomePlan.vue'
import BrandStatement from './BrandStatement.vue'
import ProjectPenalties from './ProjectPenalties.vue'
import ProjectSalesExpenses from './ProjectSalesExpenses.vue'
import ProjectHealth from './ProjectHealth.vue'
import HealthLight from './HealthLight.vue'
import DepartmentTransfer from './DepartmentTransfer.vue'
import RoleMonthBasis from './RoleMonthBasis.vue'
import { useRouter } from 'vue-router'
import { session } from './session'

const props = defineProps<{ projectId:number; initialTab:'overview'|'people'|'plans' }>()
const emit = defineEmits<{close:[]; changed:[]}>()
type Row = Record<string, any>
type ProjectDetail = {project:Row; rooms:Row[]; members:Row[]; plans:Row[]; paid_plans:Row[]; paid_fields:string[]; member_fields:string[]; plan_fields:string[]; budget_link:boolean; income_plan_link:boolean; penalty_link:boolean; brand_statement_link:boolean; sales_expense_link:boolean; health_link:boolean; transfer_link:boolean; management_link:boolean; scheme_binding_link:boolean; role_basis_link?:boolean}
const router = useRouter()
const tab = ref<typeof props.initialTab | 'income' | 'sales' | 'gsv' | 'transfer' | 'basis'>(props.initialTab)
const selectedEmployee = ref<number>()
const customReview=ref<Row>()
const payReview=ref<{member:Row;plan:Row}>()
const managementRoles:Record<string,string>={MANAGER:'部门经理',GENERAL_MANAGER:'总经理',DEPUTY_GENERAL_MANAGER:'副总经理'}
const workLinks=[['pm.monthly_target','查看项目月度目标'],['pm.shift','创建排班'],['pm.reading','经营录数与每日审核'],['pm.project_exception','查看项目异常'],['hr.payroll_run','月底工资初审']]
function navigate(code:string){
  const menu=session.menus.find(m=>m.code===code+'.menu.manage')
  if(!menu) return
  const query = code==='pm.project_exception' ? {project_id:String(props.projectId)}
    : ['pm.shift','pm.monthly_target'].includes(code) ? {from_project:String(props.projectId)} : {}
  emit('close');void router.push({path:menu.path,query})
}
type Mode = 'member'
type Choice = {value:number; label:string}
const detail = ref<ProjectDetail & {can_choose_employee?:boolean}>(), loading = ref(false), failure = ref('')
const basisRoles=computed(()=>[...new Set<string>((detail.value?.members??[]).map(r=>r.role_code).filter(v=>typeof v==='string'))])
const mode = ref<Mode>(), form = ref<Row>({}), choices = ref<Choice[]>([])
const formError = ref(''), choosing = ref(false), saving = ref(false)
let readToken = 0, formToken = 0
const canSee = (menu:string) => session.menus.some(item => item.code === menu+'.menu.manage')

const headerLabels:Record<string,string> = {name:'项目名称',project_code:'项目编号',client_name:'客户',client_id:'客户编号',
  department_name:'部门',department_id:'部门编号',starts_on:'开始日期',ends_on:'结束日期',status_code:'项目状态',
  health_code:'当前健康灯',
  assessment_note:'项目考核标准',base_service_fee:'建档服务费（元）',commission_rate:'约定佣金率',commission_amount:'约定佣金（元）',commission_note:'佣金约定',
  target_month:'建档目标月份',target_gsv:'GSV 目标（元）',target_settlement:'结款目标（元）',target_roi:'ROI 目标'}
const headerKeys = computed(() => Object.keys(headerLabels).filter(key => detail.value && key in detail.value.project
  && !(key==='client_id' && 'client_name' in detail.value.project) && !(key==='department_id' && 'department_name' in detail.value.project)))
function roomTitle(row:Row) { return row.room_name ?? (Number.isSafeInteger(row.room_id) ? '直播间 #'+row.room_id : '直播间绑定 #'+row.id) }
const rooms = computed(() => (detail.value?.rooms ?? []).filter(row => Number.isSafeInteger(row.id))
  .map(row => ({value:row.id,label:roomTitle(row)})))
const roomLabel = (id:number) => rooms.value.find(room => room.value===id)?.label ?? '—'
const period = (row:Row) => ('valid_from' in row ? display('valid_from',row.valid_from) : '—') + ' 至 '
  + (row.valid_to === null ? '长期' : display('valid_to',row.valid_to))
const team = computed(() => detail.value?.members ?? [])
const personalPlans = ref(new Map<number,string>())
const personalPlansError = ref('')
const selectableEmployees = ref(new Set<number>())
const employeeNumbers = ref(new Map<number,string>())
let planRevision = 0
async function refreshPersonalPlans() {
  const token = ++planRevision
  personalPlans.value=new Map(); selectableEmployees.value=new Set(); employeeNumbers.value=new Map(); personalPlansError.value=''
  if(tab.value!=='people' || !detail.value?.scheme_binding_link) return
  try {
    const bindings=await readProjectBindings(props.projectId)
    if(token!==planRevision) return
    for(const person of bindings.members) if(person.employee_no) employeeNumbers.value.set(person.employee_id,person.employee_no)
    if(['project_id','scheme_id','audience','employee_id'].every(key=>bindings.write_fields.includes(key))){
      selectableEmployees.value=new Set(bindings.members.map(person=>person.employee_id))
    }
    const names=new Map(bindings.options.map(option=>[option.scheme_id,boundSchemeLabel(option)]))
    const byEmployee=new Map<number,string>()
    for(const choice of bindings.choices) {
      const name=names.get(choice.scheme_id)
      if(name) byEmployee.set(choice.employee_id,name)
    }
    personalPlans.value=byEmployee
  } catch(error) {
    if(token===planRevision && !(error instanceof ApiError && error.status===403)) personalPlansError.value=errorMessage(error)
  }
}
watch(()=>[props.projectId,tab.value,detail.value?.scheme_binding_link],refreshPersonalPlans,{immediate:true})
onMounted(()=>window.addEventListener('focus',refreshPersonalPlans))
onBeforeUnmount(()=>{++planRevision;window.removeEventListener('focus',refreshPersonalPlans)})
function knownPeriod(row:Row) {
  const date = /^\d{4}-\d{2}-\d{2}$/
  return date.test(row.valid_from) && (row.valid_to===null || date.test(row.valid_to))
}
const canRoomMember=computed(()=>!!rooms.value.length && detail.value?.member_fields.includes('project_room_id'))
const canManager=computed(()=>detail.value?.member_fields.includes('project_id') ?? false)
const canAdd = computed(() => (canRoomMember.value || canManager.value) && canSee('pm.member') && detail.value?.can_choose_employee)
const removing = ref<Row>(), effectiveOn = ref(''), reason = ref('')
const calendar = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'})
const today = ()=>calendar.format(new Date())
function unlinkedHost(row:Row) {
  return row.project_room_id===null && row.role_code==='HOST' && Number.isSafeInteger(row.employee_id)
    && !team.value.some(other=>other.project_room_id && other.role_code==='HOST' && other.employee_id===row.employee_id
      && (!other.valid_to || other.valid_to>today()))
}
function requestRemoval(row:Row) {
  removing.value=row; formError.value=''; reason.value=''
  effectiveOn.value=row.valid_from>today() ? row.valid_from : today()
}
async function removeMember() {
  const row=removing.value
  if(!row || saving.value || !reason.value.trim() || !effectiveOn.value) return
  if(effectiveOn.value<row.valid_from || (row.valid_to && effectiveOn.value>=row.valid_to)) {
    formError.value='请选择成员有效期内的生效日期。'; return
  }
  saving.value=true; formError.value=''
  try {
    await request('/api/pm/members/'+row.id+'/end/','POST',{effective_on:effectiveOn.value,change_reason:reason.value.trim()})
    message.success('已更新直播间成员有效期')
    removing.value=undefined
    await refresh()
    emit('changed')
  } catch(error) {formError.value=errorMessage(error,'移出未完成。请核对成员有效期，先处理生效日及以后的排班和实播。')}
  finally {saving.value=false}
}
function paidFor(row:Row){return (detail.value?.paid_plans ?? []).filter(p=>knownPeriod(p) && knownPeriod(row) && p.role_code===row.role_code &&
  p.project_room_id===row.project_room_id && (!row.valid_to || p.valid_from<row.valid_to) && (!p.valid_to || row.valid_from<p.valid_to))}
const savingDisabled = computed(() => saving.value || choosing.value || !form.value.valid_from || !form.value.employee_id ||
  (form.value.scope!=='project' && !form.value.project_room_id) || !form.value.role_code)

async function refresh() {
  const token = ++readToken
  loading.value = true; failure.value = ''; detail.value = undefined
  try {
    const result = await request<ProjectDetail>('/api/pm/projects/'+props.projectId+'/')
    if (readToken===token) detail.value = result
  } catch (error) { if (readToken===token) failure.value=errorMessage(error) }
  finally { if (readToken===token) loading.value=false }
}
function updateHealth(project:Record<string,unknown>) {
  if (!detail.value) return
  if (detail.value.project.health_code!==project.health_code) emit('changed')
  delete detail.value.project.health_code
  Object.assign(detail.value.project, project)
}
function cancel() {
  ++formToken; mode.value=undefined; choices.value=[]; choosing.value=false; formError.value=''
}
watch(() => props.projectId, () => { cancel(); removing.value=undefined; void refresh() }, {immediate:true})
onBeforeUnmount(() => { ++readToken; ++formToken })

async function open(next:Mode, host?:Row) {
  const token = ++formToken
  mode.value=next; formError.value=''; choices.value=[]; choosing.value=true
  form.value={project_room_id:rooms.value.length===1 ? rooms.value[0].value : undefined,
    scope:canRoomMember.value ? 'room' : 'project', valid_from:undefined}
  if(host) {
    form.value.role_code='HOST'
    const room=detail.value?.rooms.find(item=>item.id===form.value.project_room_id)
    form.value.valid_from=[today(),room?.valid_from,host.valid_from].filter(Boolean).sort().pop()
    if(room?.valid_to && detail.value?.member_fields.includes('valid_to')) form.value.valid_to=room.valid_to
  }
  try {
    const rows = await allPages<Row>('/api/hr/employees/')
    if (token===formToken) choices.value=rows.filter(r=>Number.isSafeInteger(r.employee_id)).map(r=>({
        value:r.employee_id, label:[r.full_name, r.employee_no, '#'+r.employee_id].filter(Boolean).join(' · ')}))
    if(token===formToken && host && choices.value.some(item=>item.value===host.employee_id)) form.value.employee_id=host.employee_id
  } catch (error) { if (token===formToken) formError.value=errorMessage(error) }
  finally { if (token===formToken) choosing.value=false }
}
async function save() {
  if (!mode.value || savingDisabled.value) return
  const data = {...form.value}
  if (!data.valid_to) delete data.valid_to
  if (data.valid_to && data.valid_to<=data.valid_from) { formError.value='截止日期须晚于生效日期。'; return }
  const path = '/api/pm/members/'
  if(mode.value==='member' && data.scope==='project'){delete data.project_room_id;data.project_id=props.projectId}
  delete data.scope
  saving.value=true; formError.value=''
  try {
    await request(path,'POST',data)
    message.success('已关联人员')
    cancel(); await refresh()
  } catch (error) { formError.value=errorMessage(error) }
  finally { saving.value=false }
}
</script>
<template>
  <a-drawer open title="项目详情" :width="'min(860px, 100vw)'" :closable="!saving" :mask-closable="!saving"
    :keyboard="!mode && !removing && !payReview && !customReview && !saving" @close="emit('close')">
    <p v-if="loading" role="status">正在读取项目详情…</p>
    <a-alert v-else-if="failure" type="error" show-icon role="alert" :message="failure">
      <template #action><a-button size="small" @click="refresh">重试</a-button></template>
    </a-alert>
    <template v-else-if="detail">
      <div class="project-summary" data-area="pm">
        <span class="project-mark desktop-only"><UiIcon name="project" /></span>
        <div>
          <h2 class="project-title">{{ detail.project.name ?? '项目详情' }}</h2>
          <div v-if="detail.project.project_code || detail.project.department_name" class="project-meta desktop-only">
            <span v-if="detail.project.project_code">项目编号 {{ detail.project.project_code }}</span>
            <span v-if="detail.project.department_name">{{ detail.project.department_name }}</span>
          </div>
        </div>
      </div>
      <a-tabs v-model:active-key="tab" class="project-tabs">
      <a-tab-pane key="overview" tab="项目概况">
      <h3>项目信息</h3>
      <dl class="project-info"><template v-for="key in headerKeys" :key="key">
        <div v-if="key!=='name'"><dt>{{ headerLabels[key] }}</dt><dd><HealthLight v-if="key==='health_code'" :value="detail.project[key]" /><template v-else>{{ display(key,detail.project[key]) }}</template></dd></div>
      </template><div v-if="rooms.length"><dt>直播间</dt><dd>{{ rooms.map(r=>r.label).join('、') }}</dd></div></dl>
      <div class="team-actions"><template v-for="[code,text] in workLinks" :key="code"><a-button v-if="canSee(code) && (code!=='pm.monthly_target' || detail.budget_link)" @click="navigate(code)">{{ text }}</a-button></template></div>
      <ProjectHealth v-if="detail.health_link && tab==='overview'" :key="projectId" :project-id="projectId" @current="updateHealth" />
      </a-tab-pane>
      <a-tab-pane v-if="detail.role_basis_link" key="basis" tab="月度业绩归属">
        <RoleMonthBasis v-if="tab==='basis'" :project-id="projectId" :roles="basisRoles" />
      </a-tab-pane>
      <a-tab-pane v-if="detail.brand_statement_link" key="gsv" tab="月度 GSV">
        <BrandStatement v-if="tab==='gsv'" :project-id="projectId" />
      </a-tab-pane>
      <a-tab-pane v-if="detail.income_plan_link || detail.penalty_link" key="income" tab="收入约定">
        <ProjectIncomePlan v-if="detail.income_plan_link && tab==='income'" :project-id="projectId" />
        <ProjectPenalties v-if="detail.penalty_link && tab==='income'" :project-id="projectId" />
      </a-tab-pane>
      <a-tab-pane v-if="detail.sales_expense_link" key="sales" tab="销售费用">
        <ProjectSalesExpenses v-if="tab==='sales'" :project-id="projectId" />
      </a-tab-pane>
      <a-tab-pane v-if="detail.transfer_link" key="transfer" tab="转部门">
        <DepartmentTransfer v-if="tab==='transfer'" :project-id="projectId" @changed="emit('changed');refresh()" />
      </a-tab-pane>
      <a-tab-pane key="people" tab="项目人员">
      <ProjectManagement v-if="detail.management_link && tab==='people'" :key="projectId" :project-id="projectId"
        :can-assign="!!(canManager && canAdd)" :can-select-person="!!detail.can_choose_employee" @changed="refresh" />
      <div class="team-heading"><h3>项目人员</h3>
        <a-button v-if="canAdd" type="primary" @click="open('member')">关联人员</a-button>
      </div>
      <a-alert v-if="personalPlansError" :message="personalPlansError" type="error" show-icon>
        <template #action><a-button size="small" @click="refreshPersonalPlans">重新读取个人方案</a-button></template>
      </a-alert>
      <p v-if="!team.length">暂无可见的项目人员。</p>
      <ul v-else class="team-list"><li v-for="row in team" :key="row.id">
        <div><strong>{{ row.employee_name ?? (row.employee_id ? '员工 #'+row.employee_id : '—') }}</strong>
          · {{ display('role_code',row.role_code) }}
          <div v-if="row.employee_name && Number.isSafeInteger(row.employee_id)">
            <span v-if="employeeNumbers.has(row.employee_id)">工号 {{employeeNumbers.get(row.employee_id)}} · </span>员工 #{{row.employee_id}}
          </div>
          <div>{{ row.project_room_id===null ? '项目名单' : roomLabel(row.project_room_id) }} · {{ period(row) }}</div>
          <div v-if="personalPlans.has(row.employee_id)">本项目当前个人方案 · {{personalPlans.get(row.employee_id)}}</div>
          <div v-for="plan in paidFor(row)" :key="'pay'+plan.id">历史计薪方案 · {{ plan.plan_name }}（{{ period(plan) }}）
            <a-button v-if="plan.month_fields?.length" size="small" @click="payReview={member:row,plan}">核对月度绩效</a-button></div>
        </div>
        <a-button v-if="canAdd && canRoomMember && unlinkedHost(row)" type="link" @click="open('member',row)">关联直播间</a-button>
        <a-button v-if="row.custom_month_review" @click="customReview=row">按项目角色核算</a-button>
        <a-button v-if="detail.scheme_binding_link && selectableEmployees.has(row.employee_id)" @click="selectedEmployee=row.employee_id;tab='plans'">选择绩效方案</a-button>
        <a-button v-if="row.can_end && knownPeriod(row) && (!row.valid_to || row.valid_to>today())" type="link" danger @click="requestRemoval(row)">移出直播间</a-button>
      </li></ul>
      </a-tab-pane>
      <a-tab-pane v-if="detail.scheme_binding_link" key="plans" tab="绩效方案">
        <SchemeBinding v-if="tab==='plans'" :key="projectId+'-'+selectedEmployee" :project-id="projectId" :initial-employee="selectedEmployee" />
      </a-tab-pane>
      </a-tabs>
    </template>
  </a-drawer>
  <a-modal :open="!!removing" title="移出直播间" ok-text="确认移出" cancel-text="取消" :closable="!saving"
    :mask-closable="false" :keyboard="!saving" :confirm-loading="saving" :cancel-button-props="{disabled:saving}"
    :ok-button-props="{danger:true,disabled:!effectiveOn || !reason.trim()}" @ok="removeMember" @cancel="removing=undefined">
    <template v-if="removing">
      <strong>{{ removing.employee_name ?? '员工 #'+removing.employee_id }} · {{ display('role_code',removing.role_code) }} · {{ roomLabel(removing.project_room_id) }}</strong>
      <p>生效日起不再担任该直播间角色，保留员工档案和此前记录。请先处理生效日及以后的排班和实播。</p>
      <a-alert v-if="formError" type="error" :message="formError" show-icon role="alert" />
      <a-form layout="vertical">
        <LedgerField v-model="effectiveOn" field="effective_on" label="生效日期" input-id="team-end-date" required :disabled="saving" />
        <a-form-item label="移出原因" html-for="team-end-reason" required>
          <a-input id="team-end-reason" v-model:value="reason" :maxlength="255" :disabled="saving" />
        </a-form-item>
      </a-form>
    </template>
  </a-modal>
  <a-modal :open="!!mode" title="关联人员" ok-text="保存" cancel-text="取消" :closable="!saving"
    :keyboard="!saving" :mask-closable="false" :cancel-button-props="{disabled:saving}" :confirm-loading="saving"
    :ok-button-props="{disabled:savingDisabled}" @cancel="cancel" @ok="save">
    <template v-if="mode">
      <p>{{ detail?.project.name }}</p>
      <a-alert v-if="formError" :message="formError" type="error" show-icon role="alert" />
      <p v-if="choosing" role="status">正在读取可选记录…</p>
      <a-form layout="vertical" @submit.prevent="save">
        <template v-if="mode==='member'">
          <a-form-item v-if="canManager && canRoomMember" label="人员归属"><a-radio-group v-model:value="form.scope" :disabled="saving" @change="form.role_code=undefined"><a-radio-button value="room">直播间岗位</a-radio-button><a-radio-button value="project">项目管理岗位</a-radio-button></a-radio-group></a-form-item>
          <LedgerField v-if="form.scope==='room'" v-model="form.project_room_id" field="project_room_id" input-id="team-room" label="直播间" :choices="rooms" :disabled="saving" required />
          <LedgerField v-model="form.employee_id" field="employee_id" input-id="team-employee" label="员工" :choices="choices" :disabled="choosing || saving" required />
          <LedgerField v-model="form.role_code" field="role_code" input-id="team-role" :label="form.scope==='room' ? '直播间角色' : '管理角色'" :field-options="form.scope==='room' ? roomMemberRoles : managementRoles" :disabled="saving" required />
        </template>
        <LedgerField v-model="form.valid_from" field="valid_from" input-id="team-from" label="生效日期" :disabled="saving" required />
        <LedgerField v-if="detail?.member_fields.includes('valid_to')"
          v-model="form.valid_to" field="valid_to" input-id="team-to" label="截止日期（不含当日）" :disabled="saving" />
      </a-form>
    </template>
  </a-modal>
  <ProjectPayReview v-if="customReview" :project-id="props.projectId" :member-id="customReview.id" :fields="[]" :uses-settlement="false" :name="[customReview.employee_name, display('role_code',customReview.role_code)].filter(Boolean).join(' · ')" @close="customReview=undefined" />
  <ProjectPayReview v-if="payReview" :project-id="props.projectId" :member-id="payReview.member.id" :plan-id="payReview.plan.id" :fields="payReview.plan.month_fields"
    :uses-settlement="payReview.plan.needs_settlement" :settlement-fields="payReview.plan.settlement_fields" :name="[payReview.member.employee_name,payReview.plan.plan_name].filter(Boolean).join(' · ')" @close="payReview=undefined" />
</template>
<style scoped>
h3 {margin:0;font-size:1rem}
.project-info {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin:16px 0 24px}
.project-title {margin:0;font-size:20px;overflow-wrap:anywhere}
.project-info dt {font-size:13px;margin-bottom:4px}
@media(max-width:580px){.project-info{grid-template-columns:repeat(2,minmax(0,1fr))}.project-tabs :deep(.ant-tabs-tab + .ant-tabs-tab){margin-left:16px}.team-actions :deep(button){min-height:44px}}
.project-info dt,.team-list li div div {color:var(--muted)}
.project-info dd {margin:0;overflow-wrap:anywhere}
.team-heading,.team-list li,.team-actions {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.team-list {padding:0;margin:8px 0 24px;list-style:none}
.team-list li {padding:10px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.team-actions {justify-content:flex-start}
/* 抽屉挂载到 body，统一各业务标签内的条件区，不影响外层台账和手机布局。 */
@media screen and (min-width:761px) {
  .project-summary { display:flex; align-items:center; gap:12px; margin-bottom:12px }
  .project-mark { display:grid; place-items:center; flex:0 0 44px; height:44px; border-radius:var(--radius-lg); background:var(--area-soft); color:var(--area) }
  .project-mark .ui-icon { width:24px; height:24px }
  .project-title { color:var(--ink); font-weight:600; line-height:1.4 }
  .project-meta { display:flex; flex-wrap:wrap; gap:4px 16px; font-size:13px; color:var(--muted); margin-top:4px; overflow-wrap:anywhere }
  .project-tabs :deep(.ant-tabs-nav) { margin-bottom:20px }
  .project-tabs :deep(.ant-tabs-tab + .ant-tabs-tab) { margin-left:24px }
  .project-tabs :deep(.ant-tabs-tab) { padding-block:10px; font-size:14px }
  .project-tabs :deep(.ant-tabs-tab-active .ant-tabs-tab-btn) { color:var(--el-color-primary-dark-2); font-weight:var(--fw-medium) }
  .project-tabs :deep(.ant-tabs-tabpane) { min-width:0 }
  .project-tabs h3 { font-size:var(--el-font-size-medium); font-weight:600; color:var(--ink) }
  .project-info { margin:12px 0 16px; padding:16px; gap:16px 24px; border-radius:var(--radius-lg); background:var(--web-surface-quiet) }
  .project-info dd { font-variant-numeric:tabular-nums }
  .team-list li { gap:12px; padding:14px 0 }
  .team-list li > div { flex:1 1 260px; min-width:0 }
  .team-list li > div > div { margin-top:4px; font-size:13px }
  .project-tabs :deep(:is(.brand-statement, .income-plan, .penalty-panel, .sales-panel)) { max-width:none }
  .project-tabs :deep(form:is(.row, .date-filter)) {
    flex-wrap:wrap; gap:12px; margin-top:0; padding:16px; border-radius:var(--radius-lg); background:var(--web-surface-quiet)
  }
  .project-tabs :deep(form:is(.row, .date-filter) label) { min-width:170px; gap:6px }
  .project-tabs :deep(input.ant-input:is([type=month], [type=date])) { height:var(--web-field-height) }
  .project-tabs :deep(form.row + .ant-alert) { margin-top:16px }
  .project-tabs :deep(.binding-form) { background:var(--web-surface-quiet) }
  .project-tabs :deep(.binding-form > button) { justify-self:end }
  .project-tabs :deep(.penalty-panel > h3) { margin-block:20px 12px }
}
</style>
