<script setup lang="ts">
/** 从当前项目办理人员及角色方案；来源菜单、字段与目标写权分别控制入口。 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import { allPages, errorMessage, request } from './api'
import { display, labels, roiPlanRoles } from './businessResources'
import LedgerField from './LedgerField.vue'
import ProjectRoleScheme from './ProjectRoleScheme.vue'
import ProjectPayReview from './ProjectPayReview.vue'
import { useRouter } from 'vue-router'
import { session } from './session'

const props = defineProps<{ projectId:number; initialTab:'overview'|'people'|'plans' }>()
const emit = defineEmits<{close:[]}>()
type Row = Record<string, any>
type Detail = {project:Row; rooms:Row[]; members:Row[]; plans:Row[]; paid_plans:Row[]; paid_fields:string[]; member_fields:string[]; plan_fields:string[]}
const router = useRouter()
const tab = ref(props.initialTab)
const chosenMemberId = ref<number>()
const payMember=ref<Row>()
const payReview=ref<{member:Row;plan:Row}>()
const managementRoles:Record<string,string>={MANAGER:'部门经理',GENERAL_MANAGER:'总经理',DEPUTY_GENERAL_MANAGER:'副总经理'}
const workLinks=[['pm.shift','创建排班'],['pm.reading','经营录数与每日审核'],['hr.payroll_run','月底工资初审']]
function navigate(code:string){
  const menu=session.menus.find(m=>m.code===code+'.menu.manage')
  if(menu){emit('close');void router.push({path:menu.path,query:code==='pm.shift' ? {from_project:String(props.projectId)} : {}})}
}
type Mode = 'member' | 'reuse' | 'new' | 'paidReuse'
type Choice = {value:number; label:string}
const detail = ref<Detail>(), loading = ref(false), failure = ref('')
const mode = ref<Mode>(), form = ref<Row>({}), choices = ref<Choice[]>([])
const formError = ref(''), choosing = ref(false), saving = ref(false)
let readToken = 0, formToken = 0
const canSee = (menu:string) => session.menus.some(item => item.code === menu+'.menu.manage')
const roleNames:Record<string,string> = {...roiPlanRoles, PROJECT_LEAD:'项目负责人', MANAGER:'部门经理',
  DEPUTY_GENERAL_MANAGER:'副总经理', GENERAL_MANAGER:'总经理'}
const headerLabels:Record<string,string> = {name:'项目名称',project_code:'项目编号',client_name:'客户',client_id:'客户编号',
  department_name:'部门',department_id:'部门编号',starts_on:'开始日期',ends_on:'结束日期',status_code:'项目状态',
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
function applicablePlans(member:Row) {
  // 同房间同角色仍可能跨期换方案。仅用明文日期匹配，旧成员不会套上后来的方案。
  if (!Number.isSafeInteger(member.project_room_id) || !Object.hasOwn(roiPlanRoles,member.role_code) || !knownPeriod(member)) return []
  return (detail.value?.plans ?? []).filter(plan => plan.status_code==='CONFIRMED' && plan.plan_name &&
    plan.project_room_id===member.project_room_id && plan.role_code===member.role_code && knownPeriod(plan) &&
    (!member.valid_to || plan.valid_from<member.valid_to) && (!plan.valid_to || member.valid_from<plan.valid_to))
}
function knownPeriod(row:Row) {
  const date = /^\d{4}-\d{2}-\d{2}$/
  return date.test(row.valid_from) && (row.valid_to===null || date.test(row.valid_to))
}
const canRoomMember=computed(()=>!!rooms.value.length && detail.value?.member_fields.includes('project_room_id'))
const canManager=computed(()=>detail.value?.member_fields.includes('project_id'))
const canAdd = computed(() => (canRoomMember.value || canManager.value) && canSee('pm.member') && canSee('hr.employee'))
function payEligible(row:Row){return detail.value?.paid_fields.length && canSee('hr.project_plan') && Number.isSafeInteger(row.id) &&
  (row.project_room_id===null ? row.role_code in managementRoles : rooms.value.some(r=>r.value===row.project_room_id) && ['HOST','CONTROL','CONTENT','OPERATOR'].includes(row.role_code))}
function paidFor(row:Row){return (detail.value?.paid_plans ?? []).filter(p=>knownPeriod(p) && knownPeriod(row) && p.role_code===row.role_code &&
  p.project_room_id===row.project_room_id && (!row.valid_to || p.valid_from<row.valid_to) && (!p.valid_to || row.valid_from<p.valid_to))}
function schemeLines(raw:unknown):string[]{
  if(typeof raw!=='string' || raw==='***') return []
  let cfg:Row
  try {cfg=JSON.parse(raw)} catch {return []}
  const metric:Record<string,string>={project_gsv:'项目 GSV',personal_gsv:'个人 GSV',project_settlement:'项目确认结款',gsv:'GSV',settlement:'结款',roi:'ROI'}
  const lines:string[]=[]
  if(cfg.method==='FIXED') lines.push('固定绩效 '+cfg.amount+' 元')
  if(cfg.rate!==undefined) lines.push(metric[cfg.basis]+' × '+cfg.rate)
  if(cfg.method==='HOST_TIERS'){
    if(cfg.with_base) lines.push('基础 GSV 上限 '+cfg.base_gsv+' 元，基础佣金比例 '+cfg.base_rate)
    lines.push(cfg.tier_mode==='WHOLE' ? '佣金全额选档' : '佣金超额累进')
    for(const [key,label] of [['commission','佣金比例'],['roi_bands','ROI 系数']]){
      lines.push(label+'（起点 → 比例） '+cfg[key].map((v:Row)=>v.from+' → '+v.rate).join('，'))
    }
  }
  if(cfg.roi_basis) lines.push('ROI = '+String(cfg.roi_basis).toUpperCase()+' ÷ 消耗')
  if(cfg.factors && Object.keys(cfg.factors).length){
    const modes:Record<string,string>={ADD:'加权相加',MIN:'取最低',MAX:'取最高',MUL:'连乘'}
    lines.push(modes[cfg.combine]+'：'+Object.entries(cfg.factors).map(([key,value])=>metric[key]+' 完成率 × '+value).join('，'))
  }
  return lines
}
const canBind = computed(() => !!detail.value?.plan_fields.length && canSee('hr.roi_plan'))
function bindable(row:Row) { return canBind.value && rooms.value.some(r=>r.value===row.project_room_id)
  && Object.hasOwn(roiPlanRoles,row.role_code) }
const configurable = computed(() => team.value.filter(row => payEligible(row) || bindable(row)))
const chosenMember = computed(() => configurable.value.find(row => row.id === chosenMemberId.value))
function configure(row:Row) {
  chosenMemberId.value = row.id
  tab.value = 'plans'
}
const titles = {member:'关联人员', reuse:'绑定已有方案', new:'创建并绑定 ROI 方案',paidReuse:'绑定已有计薪方案'}
const newFields = ['plan_name','payout_mode','sample_gsv','sample_spend','expected_roi']
const savingDisabled = computed(() => saving.value || choosing.value || !form.value.valid_from ||
  (mode.value==='member' && (!form.value.employee_id || (form.value.scope!=='project' && !form.value.project_room_id) || !form.value.role_code)) ||
  ((mode.value==='reuse' || mode.value==='paidReuse') && !form.value.source_id) ||
  (mode.value==='new' && newFields.some(field => !String(form.value[field] ?? '').trim())))

async function refresh() {
  const token = ++readToken
  loading.value = true; failure.value = ''; detail.value = undefined
  try {
    const result = await request<Detail>('/api/pm/projects/'+props.projectId+'/')
    if (readToken===token) detail.value = result
  } catch (error) { if (readToken===token) failure.value=errorMessage(error) }
  finally { if (readToken===token) loading.value=false }
}
function cancel() {
  ++formToken; mode.value=undefined; choices.value=[]; choosing.value=false; formError.value=''
}
watch(() => props.projectId, () => { cancel(); void refresh() }, {immediate:true})
onBeforeUnmount(() => { ++readToken; ++formToken })

async function open(next:Mode, member?:Row) {
  const token = ++formToken
  mode.value=next; formError.value=''; choices.value=[]; choosing.value=next!=='new'
  form.value={project_room_id:member?.project_room_id ?? (rooms.value.length===1 ? rooms.value[0].value : undefined),
    role_code:member?.role_code, scope:canRoomMember.value ? 'room' : 'project', valid_from:undefined}
  try {
    if (next==='member') {
      const rows = await allPages<Row>('/api/hr/employees/')
      if (token===formToken) choices.value=rows.filter(r=>Number.isSafeInteger(r.employee_id)).map(r=>({
        value:r.employee_id, label:[r.full_name, r.employee_no, '#'+r.employee_id].filter(Boolean).join(' · ')}))
    } else if (next==='paidReuse' && member) {
      const plans=await allPages<Row>('/api/hr/project-plans/')
      if(token!==formToken) return
      choices.value=plans.filter(p=>p.role_code===member.role_code && Number.isSafeInteger(p.id) &&
        ['scheme','sample','expected','plan_name','plan_version_id'].every(k=>p[k]!=null && p[k]!=='***')).map(p=>({value:p.id,label:p.plan_name+' · 版本 #'+p.plan_version_id}))
      form.value.member_id=member.id
    } else if (next==='reuse') {
      const rows = await allPages<Row>('/api/hr/roi-plans/')
      // 多个角色可以引用同一版本；下拉只保留一个经授权可读取试算依据的来源。
      const seen = new Set<number>()
      const eligible = rows.filter(row => {
        if (!Number.isSafeInteger(row.id) || !Number.isSafeInteger(row.plan_version_id) || seen.has(row.plan_version_id)
          || row.status_code!=='CONFIRMED' || row.payout_mode!=='METRIC_ONLY'
          || ['plan_name','sample_gsv','sample_spend','expected_roi'].some(key => row[key]==null || row[key]==='***')) return false
        seen.add(row.plan_version_id); return true
      })
      if (token===formToken) choices.value=eligible.map(r=>({value:r.id,label:r.plan_name+' · 版本 #'+r.plan_version_id}))
    }
  } catch (error) { if (token===formToken) formError.value=errorMessage(error) }
  finally { if (token===formToken) choosing.value=false }
}
async function save() {
  if (!mode.value || savingDisabled.value) return
  const data = {...form.value}
  if (!data.valid_to) delete data.valid_to
  if (data.valid_to && data.valid_to<=data.valid_from) { formError.value='截止日期须晚于生效日期。'; return }
  const path = mode.value==='member' ? '/api/pm/members/' : mode.value==='new' ? '/api/hr/roi-plans/' :
    (mode.value==='paidReuse' ? '/api/hr/project-plans/' : '/api/hr/roi-plans/')+data.source_id+'/bind/'
  if(mode.value==='paidReuse'){delete data.role_code;delete data.project_room_id}
  if(mode.value==='member' && data.scope==='project'){delete data.project_room_id;data.project_id=props.projectId}
  delete data.scope
  delete data.source_id
  saving.value=true; formError.value=''
  try {
    await request(path,'POST',data)
    message.success(mode.value==='member' ? '已关联人员' : '已绑定角色方案')
    cancel(); await refresh()
  } catch (error) { formError.value=errorMessage(error) }
  finally { saving.value=false }
}
</script>
<template>
  <a-drawer open title="项目详情" :width="'min(860px, 100vw)'" :closable="!saving" :mask-closable="!saving"
    :keyboard="!mode && !payMember && !payReview && !saving" @close="emit('close')">
    <p v-if="loading" role="status">正在读取项目详情…</p>
    <a-alert v-else-if="failure" type="error" show-icon role="alert" :message="failure">
      <template #action><a-button size="small" @click="refresh">重试</a-button></template>
    </a-alert>
    <template v-else-if="detail">
      <h2 class="project-title">{{ detail.project.name ?? '项目详情' }}</h2>
      <a-tabs v-model:active-key="tab" class="project-tabs">
      <a-tab-pane key="overview" tab="项目概况">
      <h3>项目信息</h3>
      <dl class="project-info"><template v-for="key in headerKeys" :key="key">
        <div v-if="key!=='name'"><dt>{{ headerLabels[key] }}</dt><dd>{{ display(key,detail.project[key]) }}</dd></div>
      </template><div v-if="rooms.length"><dt>直播间</dt><dd>{{ rooms.map(r=>r.label).join('、') }}</dd></div></dl>
      <div class="team-actions"><template v-for="[code,text] in workLinks" :key="code"><a-button v-if="canSee(code)" @click="navigate(code)">{{ text }}</a-button></template></div>
      </a-tab-pane>
      <a-tab-pane key="people" tab="项目人员">
      <div class="team-heading"><h3>项目人员</h3>
        <a-button v-if="canAdd" type="primary" @click="open('member')">关联人员</a-button>
      </div>
      <p v-if="!team.length">暂无可见的项目人员。</p>
      <ul v-else class="team-list"><li v-for="row in team" :key="row.id">
        <div><strong>{{ row.employee_name ?? (row.employee_id ? '员工 #'+row.employee_id : '—') }}</strong>
          · {{ roleNames[row.role_code] ?? display('role_code',row.role_code) }}
          <div>{{ row.project_room_id===null ? '项目名单' : roomLabel(row.project_room_id) }} · {{ period(row) }}</div>
          <div v-for="plan in applicablePlans(row)" :key="plan.id">绩效方案 · {{ plan.plan_name }}（{{ period(plan) }}）</div>
          <div v-for="plan in paidFor(row)" :key="'pay'+plan.id">计薪方案 · {{ plan.plan_name }}（{{ period(plan) }}）
            <a-button v-if="plan.month_fields?.length" size="small" @click="payReview={member:row,plan}">核对月度绩效</a-button></div>
        </div>
        <a-button v-if="payEligible(row) || bindable(row)" @click="configure(row)">设置绩效</a-button>
      </li></ul>
      </a-tab-pane>
      <a-tab-pane key="plans" tab="绩效方案">
      <div v-if="configurable.length" class="plan-editor">
        <h3>配置角色绩效</h3>
        <label for="scheme-role">人员与角色</label>
        <select id="scheme-role" v-model="chosenMemberId">
          <option :value="undefined" disabled>请选择人员与角色</option>
          <option v-for="row in configurable" :key="row.id" :value="row.id">{{ row.employee_name ?? '员工' }} · {{ roleNames[row.role_code] }} · {{ row.project_room_id===null ? '全项目' : roomLabel(row.project_room_id) }} · {{ period(row) }}</option>
        </select>
          <div v-if="chosenMember ? payEligible(chosenMember) : configurable.some(payEligible)" class="plan-kind"><strong>角色计薪</strong><div class="team-actions">
            <a-button type="primary" :disabled="!chosenMember" @click="payMember=chosenMember">创建绩效方案</a-button>
            <a-button :disabled="!chosenMember" @click="open('paidReuse',chosenMember)">绑定已有计薪方案</a-button>
          </div></div>
          <div v-if="chosenMember ? bindable(chosenMember) : configurable.some(bindable)" class="plan-kind"><strong>整月 ROI 核对</strong><div class="team-actions">
            <a-button :disabled="!chosenMember" @click="open('new',chosenMember)">创建并绑定 ROI 方案</a-button>
            <a-button :disabled="!chosenMember" @click="open('reuse',chosenMember)">绑定已有 ROI 方案</a-button>
          </div></div>
      </div>
      <div v-else-if="canAdd && (detail.paid_fields.length || detail.plan_fields.length)" class="plan-editor">
        <p>当前没有可配置绩效的角色。请先在项目人员中关联管理岗位或直播间岗位。</p>
        <div><a-button @click="tab='people'">前往项目人员</a-button></div>
      </div>
      <h3>已绑定方案</h3>
      <p v-if="!detail.plans.length && !detail.paid_plans.length">暂无可见的角色绩效方案。</p>
      <ul v-else class="team-list"><li v-for="row in detail.plans" :key="row.id">
        <div><strong>{{ row.plan_name ?? '方案' }}</strong><span v-if="row.plan_version_id"> · 版本 #{{ row.plan_version_id }}</span>
          <div>{{ roomLabel(row.project_room_id) }} · {{ roleNames[row.role_code] ?? display('role_code',row.role_code) }} · {{ period(row) }}
            <span v-if="row.status_code"> · {{ display('status_code',row.status_code) }}</span></div>
        </div>
      </li></ul>
      <ul v-if="detail.paid_plans.length" class="team-list"><li v-for="p in detail.paid_plans" :key="p.id"><div><strong>{{ p.plan_name }}</strong> · {{ roleNames[p.role_code] }}
        <div>{{ p.project_room_id===null ? '全项目' : roomLabel(p.project_room_id) }} · {{ period(p) }} · 版本 #{{ p.plan_version_id }}</div>
        <div v-if="p.expected!=null">确认样例金额 {{ p.expected }} 元</div>
        <details v-if="schemeLines(p.scheme).length"><summary>查看计薪规则</summary><p v-for="line in schemeLines(p.scheme)" :key="line">{{ line }}</p></details></div></li></ul>
      </a-tab-pane>
      </a-tabs>
    </template>
  </a-drawer>
  <a-modal :open="!!mode" :title="mode ? titles[mode] : ''" ok-text="保存" cancel-text="取消" :closable="!saving"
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
          <LedgerField v-model="form.role_code" field="role_code" input-id="team-role" :label="form.scope==='room' ? '直播间角色' : '管理角色'" :field-options="form.scope==='room' ? roiPlanRoles : managementRoles" :disabled="saving" required />
        </template>
        <template v-else>
          <p>{{ roleNames[form.role_code] }} · {{ form.role_code in managementRoles ? '本项目' : roomLabel(form.project_room_id) }}。在有效期内担任此角色的人员共用所选版本。</p>
          <template v-if="mode==='reuse' || mode==='paidReuse'">
            <a-form-item label="已发布方案" html-for="team-plan" required><a-select id="team-plan" v-model:value="form.source_id"
              :options="choices" show-search option-filter-prop="label" :disabled="saving || choosing" /></a-form-item>
            <p v-if="!choosing && !formError && !choices.length">暂无可复用的方案，可返回绩效方案页创建。</p>
          </template>
          <template v-else><LedgerField v-for="key in newFields" :key="key" v-model="form[key]" :field="key"
            :input-id="'team-'+key" :label="labels[key]" :disabled="saving" required /></template>
        </template>
        <LedgerField v-model="form.valid_from" field="valid_from" input-id="team-from" label="生效日期" :disabled="saving" required />
        <LedgerField v-if="(mode==='member' ? detail?.member_fields : mode==='paidReuse' ? detail?.paid_fields : detail?.plan_fields)?.includes('valid_to')"
          v-model="form.valid_to" field="valid_to" input-id="team-to" label="截止日期（不含当日）" :disabled="saving" />
      </a-form>
    </template>
  </a-modal>
  <ProjectRoleScheme v-if="payMember" :member-id="payMember.id" :role="payMember.role_code" :person="payMember.employee_name ?? roleNames[payMember.role_code]"
    :scope="(payMember.project_room_id===null ? '项目' : roomLabel(payMember.project_room_id))+' · '+roleNames[payMember.role_code]" :can-end="!!detail?.paid_fields.includes('valid_to')"
    @close="payMember=undefined" @saved="payMember=undefined; refresh()" />
  <ProjectPayReview v-if="payReview" :project-id="props.projectId" :member-id="payReview.member.id" :plan-id="payReview.plan.id" :fields="payReview.plan.month_fields"
    :uses-settlement="payReview.plan.needs_settlement" :name="[payReview.member.employee_name,payReview.plan.plan_name].filter(Boolean).join(' · ')" @close="payReview=undefined" />
</template>
<style scoped>
h3 {margin:0;font-size:1rem}
.project-info {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin:16px 0 24px}
.project-title {margin:0;font-size:20px;overflow-wrap:anywhere}
.project-info dt {font-size:13px;margin-bottom:4px}
.plan-editor {display:grid;gap:12px;margin-bottom:24px;padding:16px;background:var(--canvas);border-radius:8px}
.plan-editor select {max-width:100%;min-width:0;min-height:36px;border:1px solid var(--control-border,#a6b2c3);border-radius:8px;background:var(--surface);padding:6px 8px;font:inherit}
.plan-kind {display:grid;gap:8px;padding-top:12px;border-top:1px solid var(--line)}
@media(max-width:580px){.project-info{grid-template-columns:repeat(2,minmax(0,1fr))}.project-tabs :deep(.ant-tabs-tab + .ant-tabs-tab){margin-left:16px}.team-actions :deep(button){min-height:44px}}
.project-info dt,.team-list li div div {color:var(--muted)}
.project-info dd {margin:0;overflow-wrap:anywhere}
.team-heading,.team-list li,.team-actions {display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.team-list {padding:0;margin:8px 0 24px;list-style:none}
.team-list li {padding:10px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
.team-actions {justify-content:flex-start}
</style>
