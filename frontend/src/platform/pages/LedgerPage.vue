<script setup lang="ts">
/** 三系统正式资源共用的列表和操作表单。字段及操作均以本次授权投影为准。 */
import { useLatestQuery } from '../search'
import UiIcon from '../../shared/UiIcon.vue'
import { computed, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import { allPages, ApiError, createProject, errorMessage, readQuery, request } from '../api'
import { narrowed, onVisibleRefresh, temporaryFailure, updatedTime, visibleSnapshot } from '../refresh'
import { financeReportLink, reportQueryValue } from '../financeReportLink'
import { monthlyWorkspace } from '../resourceMenus'
import { session } from '../session'
import { approvalSummary, refreshApprovalCount, reimbursementMenu } from '../reimbursementApprovals'
import { adjustmentLabels, wageEntryLabels, budgetLabels, businessResources, commandFields, commandNames, display, labels, lineFields, relations, roiPlanRoles, roomMemberRoles, type Resource } from '../businessResources'
import ledgerLayouts from '../ledgerLayouts.json'
import ManualPerformanceResult from '../ManualPerformanceResult.vue'
import LedgerField from '../LedgerField.vue'
import RentRooms from '../RentRooms.vue'
import ManualPaymentMatch from '../ManualPaymentMatch.vue'
import ViolationEntry from '../ViolationEntry.vue'
import ViolationRules from '../ViolationRules.vue'
import MetricQueryPanel from '../MetricQueryPanel.vue'
import ShiftQueryPanel from '../ShiftQueryPanel.vue'
import RosterFilters from '../RosterFilters.vue'
import RosterAccountBinding from '../RosterAccountBinding.vue'
import RosterWithdrawHire from '../RosterWithdrawHire.vue'
import RosterImport from '../RosterImport.vue'
import RosterSocialBills from '../RosterSocialBills.vue'
import PayrollSocialSource from '../PayrollSocialSource.vue'
import PayrollIncomeCalendar from '../PayrollIncomeCalendar.vue'
import PayrollGrossComposition from '../PayrollGrossComposition.vue'
import PayrollWageSource from '../PayrollWageSource.vue'
import PayrollPerformanceSources from '../PayrollPerformanceSources.vue'
import PayrollFilters from '../PayrollFilters.vue'
import RosterProjects from '../RosterProjects.vue'
import RosterGradeHistory from '../RosterGradeHistory.vue'
import RosterWages from '../RosterWages.vue'
import ShiftHostField from '../ShiftHostField.vue'
import OpeningRoomStaff, {type RoomAssignment} from '../OpeningRoomStaff.vue'
import ShiftLocation from '../ShiftLocation.vue'
import ScheduleReleaseFields from '../ScheduleReleaseFields.vue'
import ScheduleCrew from '../ScheduleCrew.vue'
import DutyShortcut from './DutyShortcut.vue'
import { isMainlandMobile } from '../../shared/mobile'
import { checkHire, employeeNumberHint, hireGroups, hirePlaceholders, rosterDepartment, rosterDetailGroups, rosterGroups } from '../rosterFields'
import RosterVerificationHistory from '../RosterVerificationHistory.vue'
import HireManager from '../HireManager.vue'
import AttendanceAssignment from '../AttendanceAssignment.vue'
import ProfitRanking from './ProfitRanking.vue'
import BoardProgress from '../BoardProgress.vue'
import AttendanceFilters from '../AttendanceFilters.vue'
import FeishuAttendance from '../FeishuAttendance.vue'
import AttendanceFilePreview from '../AttendanceFilePreview.vue'
import ReimbursementApplicant from '../ReimbursementApplicant.vue'
import ReimbursementPayableLine from '../ReimbursementPayableLine.vue'
import DepartmentParent from '../DepartmentParent.vue'
import PayrollSourceChoices from '../PayrollSourceChoices.vue'
import RoiPlanScope from '../RoiPlanScope.vue'
import ProjectTeam from '../ProjectTeam.vue'
import CommissionReviewMembers from '../CommissionReviewMembers.vue'
import HealthLight from '../HealthLight.vue'
import ProjectHealth from '../ProjectHealth.vue'
import InvoiceSettlement from '../InvoiceSettlement.vue'
import InvoiceProjectBasis from '../InvoiceProjectBasis.vue'
import AllocationPreview from '../AllocationPreview.vue'
import ProjectMonthClose from '../ProjectMonthClose.vue'
import ProjectCostEntry from '../ProjectCostEntry.vue'
import IncomeAllocationPicker from '../IncomeAllocationPicker.vue'
import ReimbursementLines from '../ReimbursementLines.vue'
import ReimbursementTotal from '../../business/ReimbursementTotal.vue'
import { reimbursementTotal } from '../../business/reimbursementAmounts'
import PositionGroups from './PositionGroups.vue'
import LedgerRowActions from '../LedgerRowActions.vue'
import ShiftOperatingDay from '../ShiftOperatingDay.vue'
import ShiftReviewDialog from '../ShiftReviewDialog.vue'
import ShiftReplacement from '../ShiftReplacement.vue'
import ShiftRepeat from '../ShiftRepeat.vue'
import ShiftStaffingReview from '../ShiftStaffingReview.vue'
import { shiftDateError } from '../shiftDates'
import FunnelSourcesPanel from '../../business/FunnelSourcesPanel.vue'
import MetricScreenshot from '../MetricScreenshot.vue'
import type { ScreenMetric } from '../api'
import CumulativeIntervalFields from '../CumulativeIntervalFields.vue'
import { catalog, type RowAction } from '../rowActions'
import { formatDateTime } from '../../shared/dateTime'
import CountShares from '../CountShares.vue'
import MultiRoleShares from '../MultiRoleShares.vue'
import ManagementShares from '../ManagementShares.vue'
import HostShares from '../HostShares.vue'
import { laborWeight } from '../payrollProcessingActions'
import { formatDecimal } from '../../shared/decimal'
import {businessOption,identityValue,intervalText,locationText,personText} from '../objectIdentity'
import AdoptedSource from '../AdoptedSource.vue'
import {amountSources,sourceTitle} from '../adoptedFields'
import AttributionSources from '../AttributionSources.vue'
import { uploadInvoiceOriginal, openInvoiceOriginal } from '../invoiceOriginal'
import { invoiceLabels } from '../invoiceActions'
import type { Page as ApiPage } from '../../shared/types'

const props = defineProps<{ resource:Resource }>()
const route = useRoute(), router = useRouter()
const monthWorkspaceSource=computed(()=>['pm.close_review.menu.manage','pm.month_result.menu.manage'].includes(props.resource.menu)
  && route.query.from_month_workspace==='1')
const monthWorkspaceReturn=computed(()=>({path:'/pm',query:{period_month:route.query.period_month,
  project_id:route.query.project_id,workspace_ref:route.query.workspace_ref}}))
type Row = Record<string, any>
/** 书签中的品牌、账期、列表记录与抽屉原单须对应同一份当前可见月结依据。 */
async function selectedMonthRecord(signal: AbortSignal):Promise<Row|null> {
  const {period_month:month,workspace_record:id,project_id:project,workspace_ref:reference,view_month_result:detail}=route.query
  if(typeof month!=='string' || !/^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(month)
    || typeof id!=='string' || !/^[1-9]\d*$/.test(id) || (detail!==undefined && detail!==id))return null
  type Option={project_id?:number;review?:number;result?:number}
  const base=props.resource.api, review=props.resource.menu==='pm.close_review.menu.manage'
  const {projects}=await readQuery<{projects:Option[]}>(base+'workspace-projects/?period_month='+month,signal)
  // 只见核对或月结编号的岗位，以工作台返回的同一编号匹配，无需额外授予项目档案。
  const matches=projects.some(option=>{
    const sameProject=project!==undefined ? typeof project==='string' && String(option.project_id)===project && !!option.project_id
      : !option.project_id && reference===(option.review?'v'+option.review:'r'+option.result)
    return sameProject && String(review?option.review:option.result)===id
  })
  return matches ? readQuery<Row>(base+id+'/'+(review?'?period_month='+month:''),signal) : null
}
type IncomeFilterOptions = {project_name:boolean; departments:{id:number; name:string}[]}
const incomeStatusLabels = {income_status:'收入确认状态',invoice_status:'开票状态',payment_status:'回款状态'} as const
type IncomeStatus = keyof typeof incomeStatusLabels
type StatusOptions = Partial<Record<IncomeStatus,Record<string,string>>>
interface Page extends ApiPage<Row> {
  register_violation?:boolean; view_violation_rules?:boolean
  sync_feishu?:boolean; preview_file?:boolean
  count_share?:boolean; choose_departments?:boolean; manage_share?:boolean
  capabilities?:{ can_create:boolean; create_fields:string[]; expense_bearers?:string[]; can_import?:boolean; payroll_imports?:('wage'|'social')[]; can_view_project_basis?:boolean; room_staff_departments?:number[]; dated_staff_departments?:number[] }
  filter_options?:IncomeFilterOptions
  status_filters?:StatusOptions
  filter_fields?:string[]
  max_range_months?:number
  gmv_page_total?:string
  filter_totals?:{ total_gmv?:string|null; final_gsv?:string|null }
}
type Choice = {value:number;label:string;department?:number;defaultGrade?:number|null}
const canCountShare=ref(false), chooseShareDepartments=ref(false)
const canManageShare=ref(false)
const violationEntry=ref(false), violationRules=ref(false)
// 列表按页整体替换，详情和表单另有草稿。宽表无需给每个嵌套快照创建深层代理。
const rows = shallowRef<Row[]>([]), total = ref(0), page = ref(1), loading = ref(false), error = ref('')
const updated = ref(''), refreshWarning = ref(''), refreshing = ref(false)
const progress = ref<InstanceType<typeof BoardProgress>>()
const pageSize = ref(20)
const periodMonth = ref('')
const endMonth = ref(''), maxIncomeMonths = ref(0)
const asOf = ref('')
const incomeOptions = ref<IncomeFilterOptions>()
const incomeStatuses = ref<StatusOptions>({})
const statusKeys = Object.keys(incomeStatusLabels) as IncomeStatus[]
// 输入中的条件只在提交查询后采用，翻页和查原单时沿用已提交的条件。
const emptyIncomeFilter = {projectName:'', department:'', income_status:'', invoice_status:'', payment_status:''}
const incomeDraft = ref({...emptyIncomeFilter}), incomeFilter = ref({...emptyIncomeFilter})
const hasIncomeFilter = computed(() => Object.values(incomeFilter.value).some(Boolean) || Object.values(incomeDraft.value).some(Boolean))
const incomeDepartments = computed(() => {
  const choices = incomeOptions.value?.departments ?? []
  const names = new Map<string, number>()
  for (const dept of choices) names.set(dept.name, (names.get(dept.name) ?? 0) + 1)
  return choices.map(dept => ({value:String(dept.id), label:names.get(dept.name)! > 1 ? dept.name+'（#'+dept.id+'）' : dept.name}))
})
const payrollFields = ref<string[]>([]), payrollFilter = ref<Record<string,string>>({})
const isPayroll = props.resource.menu === 'hr.payroll.menu.manage'
const isMonthMetric = props.resource.menu === 'pm.month_metric.menu.manage'
const metricFields = ref<string[]>([]), metricFilter = ref<Record<string,string>>({}), metricPageTotal = ref<string>()
const metricTotals = ref<Page['filter_totals']>()
function applyMetricFilter(values:Record<string,string>) {
  metricFilter.value = values
  void load(1)
}
function applyPayrollFilter(values:Record<string,string>) {
  payrollFilter.value=values
  void load(1)
}
const rosterFilter = ref<Record<string,string>>({})
function applyRosterFilter(values:Record<string,string>) {
  rosterFilter.value=values
  void load(1)
}
const isEmployee = props.resource.menu === 'hr.employee.menu.manage'
const rosterImportAllowed = ref(false)
const invoiceBasisAllowed = ref(false)
const payrollImports=ref<('wage'|'social')[]>([])
const actions = catalog[props.resource.menu] ?? {}
const isReceivable = props.resource.menu === 'finance.receivable.menu.list'
const isInvoice = props.resource.menu === 'finance.invoice.menu.list'
const isManualExpense = props.resource.menu === 'finance.manual_expense.menu.list'
const expenseMonthFilter = ref(false)
const canFindVoucher = ref(false), voucherNumber = ref('')
const expenseBearers = ref<string[]>([])
const expenseTargets = computed<string[]>(() => action.value==='create' ? expenseBearers.value : current.value?.revise_bearers ?? [])
const expenseLabels:Record<string,string> = {id:'补录编号',entity_name:'凭据主体',voucher_no:'凭据号',voucher_line:'凭据行号',
  period_month:'费用所属月',expense_subject:'费用科目',amount:'金额（元）',bearer_code:'费用归属',
  project_id:'项目',department_id:'部门',project_detail:'项目费用明细',project_name:'承担项目',department_name:'承担部门',source_reference:'费用说明及依据',
  rent_rooms:'房号分摊明细', reimbursement_payment_id:'报销实付编号', payment_reference_label:'对应报销实付',operating_mapping:'手录科目的报表归类',
  correction_reason:'更正原因',supersedes_id:'上一版编号',revision_no:'版本',status_code:'确认状态'}
const isReimbursement = props.resource.menu === reimbursementMenu
const pendingOnly = computed(() => isReimbursement && route.query.pending_approval === '1')
const isProjectIncome = props.resource.menu === 'finance.project_income.menu.list'
const isPosition = props.resource.menu === 'hr.position.menu.manage'
const isDepartment = props.resource.menu === 'hr.department.menu.manage'
const departmentParentReady = ref(false)
const isRoom = props.resource.menu === 'pm.room.menu.manage'
const isWageEntry = props.resource.menu === 'hr.wage_entry.menu.manage'
const isPayrollRun = props.resource.menu === 'hr.payroll_run.menu.manage'
const isAttendance = props.resource.menu === 'hr.attendance_month.menu.manage'
const fromPayrollWorkspace = computed(()=>[isAttendance,isPayrollRun,isPayroll,props.resource.menu==='hr.employee_cost.menu.manage'].some(Boolean)
  && Object.hasOwn(route.query,'pay_month'))
const scopeMonth = computed(()=>typeof route.query.pay_month==='string'?route.query.pay_month:'')
const scopeDepartment = computed(()=>typeof route.query.pay_department==='string'?route.query.pay_department:'')
const payrollReturn = computed(()=>({path:'/hr',query:{pay_month:scopeMonth.value,pay_department:scopeDepartment.value||undefined}}))
function applyPayrollContext(params:URLSearchParams){
  // 人员筛选只在当前工资月和部门内生效，无效深链接不退回全量查询。
  if(!/^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(scopeMonth.value)
    || (route.query.pay_department!==undefined && !/^[1-9]\d*$/.test(scopeDepartment.value)))throw new Error('核薪月份或部门无效，请返回人力资源重新选择。')
  params.set('period_month',scopeMonth.value)
  if(scopeDepartment.value)params.set('workspace_department',scopeDepartment.value)
}
const feishu=ref<InstanceType<typeof FeishuAttendance>>(), canSyncFeishu=ref(false)
const canPreviewAttendanceFile=ref(false)
const attendanceFields = ref<string[]>([])
const attendanceFilter = ref<Record<string, string>>({})
function applyAttendanceFilter(values: Record<string, string>) {
  attendanceFilter.value = fromPayrollWorkspace.value ? {...values,period_month:scopeMonth.value} : values
  void load(1)
}
const isManualAdjustment = props.resource.menu === 'hr.performance_adjustment.menu.manage'
const adjustmentFields = ref<string[]>([])
const adjustmentDraft = ref<Record<string,string>>({})
const adjustmentFilter = ref<Record<string,string>>({})
function searchAdjustments(clear=false) {
  if (clear) adjustmentDraft.value = {}
  adjustmentFilter.value = Object.fromEntries(adjustmentFields.value.flatMap(key => {
    const value = adjustmentDraft.value[key]?.trim()
    return value ? [[key,value]] : []
  }))
  void load(1)
}
const isRoiPlan = props.resource.menu === 'hr.roi_plan.menu.manage'
const isProject = props.resource.menu === 'pm.project.menu.manage'
const commissionQueryKeys = ['commission_project','commission_rule','commission_role','commission_month'] as const
const hasCommissionQuery = computed(() => isProject && commissionQueryKeys.some(key => key in route.query))
const commissionContext = computed(() => {
  if (!hasCommissionQuery.value) return
  const [project, rule, role, month] = commissionQueryKeys.map(key => route.query[key])
  if (typeof project !== 'string' || !/^[1-9]\d*$/.test(project) || !Number.isSafeInteger(Number(project))
    || typeof rule !== 'string' || !/^[1-9]\d*$/.test(rule) || !Number.isSafeInteger(Number(rule))
    || typeof role !== 'string' || !/^[A-Z_]{1,32}$/.test(role)
    || typeof month !== 'string' || !/^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(month)) return
  return {projectId:Number(project),ruleId:Number(rule),role,month}
})
function closeCommissionContext() {
  const query = {...route.query}
  for (const key of commissionQueryKeys) delete query[key]
  void router.replace({path:route.path,query})
}
const isBudget = props.resource.menu === 'pm.monthly_target.menu.manage'
const budgetMonthFilter = ref(false)
const budgetProject = computed(() => {
  const id = Number(route.query.from_project)
  return isBudget && Number.isSafeInteger(id) && id > 0 ? id : undefined
})
const isLiveInterval = props.resource.menu === 'pm.live_interval.menu.manage'
const isAttribution = props.resource.menu === 'pm.attribution.menu.manage'
const cumulativeMode = ref(false)
function emptyCumulative() {
  return { series:'', since:'', gmv:{opening:'',closing:''}, ad_spend:{opening:'',closing:''} }
}
const cumulative = ref(emptyCumulative())
const isShift = props.resource.menu === 'pm.shift.menu.manage'
const shiftFields = ref<string[]>([]), shiftFilter = ref<Record<string,string>>({})
function applyShiftFilter(values:Record<string,string>) {
  shiftFilter.value = values
  void load(1)
}
const isRelease = props.resource.menu === 'pm.schedule_release.menu.manage'
const shiftShareFields = ['host_share_percent','second_host_share_percent']
function shiftPersonField(field:string):field is 'host_id'|'second_host_id'|'control_id' {
  return field==='host_id' || field==='second_host_id' || field==='control_id'
}
const isMember = props.resource.menu === 'pm.member.menu.manage'
const teamProject = ref<number>()
const healthProject = ref<Row>()
function syncHealth(project:Record<string,unknown>) {
  if (healthProject.value && healthProject.value.health_code !== project.health_code) refreshList()
}
const projectTab = ref<'overview' | 'people' | 'plans'>('overview')
function openProject(id:number, tab:'overview'|'people'|'plans') {
  projectTab.value = tab
  teamProject.value = id
}
const shiftProject = ref<number>()
const operatingShift = ref<number>()
const funnelSession = ref<number>()
const funnelDialogOpen = ref(false)
const openingStep = ref(1)
const shiftCrewRevision = ref(0)
const shiftLocationLabel = ref('')
const roomStaff = ref<RoomAssignment[]>([])
const staffDepartments = ref<number[]>([]), datedStaffDepartments = ref<number[]>([])
const commissionKinds = ['commission_rate','commission_amount','commission_note']
const commissionField = ref('commission_rate')
const departmentNames = ref(new Map<number, string>())
const positionGroups = ref<InstanceType<typeof PositionGroups>>()
const panel = ref<HTMLElement>()
const compact = ref(false)
let panelObserver:ResizeObserver | undefined
const allowed = ref<string[]>([]), createAllowed = ref(false)
const measurementFields: Record<string,string[]> = {
  'pm.reading.menu.manage':['gmv','ad_spend','gsv'],
  'pm.live_interval.menu.manage':['gmv','ad_spend'],
  'pm.attribution.menu.manage':['personal_gmv','personal_gsv','personal_ad_spend'],
}
const canCreate = computed(() => createAllowed.value && props.resource.fields.length > 0 && props.resource.fields.filter(k=>!props.resource.optional.includes(k)).every(k=>allowed.value.includes(k))
  && (!measurementFields[props.resource.menu] || measurementFields[props.resource.menu].some(key=>allowed.value.includes(key)))
  && (!props.resource.fields.includes('lines') || ['amount','category_code','subcategory_code'].every(key => allowed.value.includes('line_'+key))))
const current = ref<Row>(), action = ref(''), form = ref<Row>({}), saving = ref(false), formError = ref('')
const shiftTimeHint = computed(() => isShift && ['create','edit'].includes(action.value)
  ? shiftDateError(form.value.business_date ?? current.value?.business_date,form.value.planned_start_at,form.value.planned_end_at) : '')
const newerFormRow = ref<Row>()
let formListRow: Row | undefined
const expenseTotal = computed(() => reimbursementTotal(form.value.lines ?? []))
// 改正金额后撤下本次提交的旧提示；网络和权限等其他错误仍保留。
watch(() => isReimbursement && expenseTotal.value.issue, (_, previous) => {
  if (previous && formError.value === previous) formError.value = ''
})
// 换房间时清空上一班组的人选及其份额，保留业务日和时段方便连续排班。
watch(() => form.value.project_room_id, () => {
  if (isShift && action.value==='create') {
    for (const field of ['host_id','second_host_id','control_id',...shiftShareFields]) delete form.value[field]
  }
}, {flush:'sync'})
// 改月时先取消旧任职，避免奖扣组件以新月份查询上一任职的原单。
watch(() => form.value.period_month, () => {
  if (isPayrollRun && action.value === 'create') delete form.value.assignment_id
}, {flush:'sync'})
// 月份或任职变更时，清除原任用选过的绩效及合并依据。工资修订沿用原单。
watch([() => form.value.period_month, () => form.value.assignment_id], () => {
  if (isPayrollRun && action.value === 'create') {
    delete form.value.performance_ids
    delete form.value.performance_merge_basis
    delete form.value.adjustment_ids
  }
})
const allocationPreview = ref<InstanceType<typeof AllocationPreview>>()
const payableLineReady = ref(false)
const pickingProject = ref<{id:number;month:string}>()
const allocating = computed(() => (isReceivable || isProjectIncome) && action.value === 'allocate')
const awaitingPreview = computed(() => (allocating.value && !allocationPreview.value?.canSubmit)
  || (isReimbursement && action.value === 'pay_line' && !payableLineReady.value))
const suggestedGross = ref<string>(), sourceSettlementMonth = ref<string>(), prefilledGross = ref<string>()
// 用十进制文本比较金额，避免大额票据经浏览器浮点数转换后丢失分位差额。
function comparableAmount(value:unknown) {
  const match = /^\+?(\d+)(?:\.(\d+))?$/.exec(String(value ?? '').trim())
  return match && match[1].replace(/^0+(?=\d)/,'') + '.' + (match[2] ?? '').replace(/0+$/,'')
}
const referenceAmount = computed(() => action.value === 'create' ? suggestedGross.value : current.value?.suggested_gross_amount)
const missingReason = '票面金额与结算建议不同，请填写首次调额理由。'
const adjustsInvoice = computed(() => isInvoice && comparableAmount(referenceAmount.value) !== null
  && comparableAmount(form.value.gross_amount) !== null && comparableAmount(form.value.gross_amount) !== comparableAmount(referenceAmount.value))
function selectInvoiceSource(id?:number, amount?:string, settlementMonth?:string, remaining?:string) {
  const data = form.value
  if (data.gross_amount == null || data.gross_amount === '' || (prefilledGross.value !== undefined &&
      comparableAmount(data.gross_amount) === comparableAmount(prefilledGross.value))) data.gross_amount = remaining ?? amount
  prefilledGross.value = remaining ?? amount
  const nextMonth = settlementMonth?.slice(0,7)
  if (!data.settlement_period_month || data.settlement_period_month === sourceSettlementMonth.value) {
    data.settlement_period_month = nextMonth
  }
  sourceSettlementMonth.value = nextMonth
  if (id !== data.settlement_feedback_id) delete data.initial_adjustment_reason
  data.settlement_feedback_id = id; suggestedGross.value = amount
}
// 天、小时与场次间没有固定换算；经办人主动切换单位后，重新填写本次计薪口径。
watch(() => form.value.unit_code, (unit, previous) => {
  if (isAttendance && action.value && unit && previous && unit !== previous) {
    for (const field of ['required_units','credited_units','rest_units']) delete form.value[field]
  }
})
const detail = ref<Row>(), detailOpen = ref(false), detailError = ref(''), detailBusy = ref(false)
const newerDetail = ref<Row>()
let detailUrl = ''
const detailIncomeMonth = ref('')
const choices = ref<Record<string,Choice[]>>({}), choiceBusy = ref(false)
const prefillBusy = ref(false), prefillFailed = ref(false), original = ref<File>()
const activeSpec = computed<RowAction | undefined>(() => actions[action.value])
const optional = computed(() => action.value==='create' ? props.resource.optional : activeSpec.value?.optional ?? ['refund_id'])
const writable = computed<string[]>(() => action.value==='create' ? allowed.value : current.value?.action_fields?.[action.value] ?? [])
const rosterOriginal = ref<Row>({})
// 在职和工号写权限由接口按行判定。编辑时以最新详情的可读值为准，未授权或脱敏时不展示改号入口。
const currentEmployeeNo = computed(() => {
  if (!isEmployee || !['edit','regularize'].includes(action.value) || !writable.value.includes('employee_no')) return ''
  const row = action.value==='edit' ? rosterOriginal.value : current.value
  if (row?.action_fields && !row.action_fields[action.value]?.includes('employee_no')) return ''
  return typeof row?.employee_no==='string' && row.employee_no!=='***' ? row.employee_no : ''
})
const fields = computed(() => action.value === 'create' ? props.resource.fields.filter(k=>allowed.value.includes(k)) :
  (activeSpec.value?.fields ?? commandFields[action.value] ?? []).filter(k => writable.value.includes(k)
    && (!isEmployee || k!=='employee_no' || currentEmployeeNo.value)))
const rosterForm = computed(() => isEmployee && ['create','edit'].includes(action.value))
const registeringHire = computed(() => isEmployee && action.value==='create')
const hireAttempted = ref(false)
const unavailableHireChoices = computed(() => registeringHire.value && !choiceBusy.value
  ? ['department_id','position_id'].filter(k=>fields.value.includes(k) && !choices.value[relations[k]]) : [])
const rosterVisible = computed(() => fields.value.filter(key => {
  if (rosterGroups[1].fields.includes(key)) return (form.value.employment_type_code ?? current.value?.employment_type_code) === 'PROBATION'
  if (rosterGroups[3].fields.includes(key)) return rosterGroups[3].fields.every(k => fields.value.includes(k))
  if (rosterGroups[4].fields.includes(key)) return form.value.identity_type_code!=='CN_ID'
    && fields.value.includes('demographic_source_ref') && fields.value.some(k=>['verified_birth_on','verified_sex'].includes(k))
  return true
}))
const rosterHeadings = computed(() => Object.fromEntries((registeringHire.value ? hireGroups : rosterGroups).flatMap(group => {
  const first = group.fields.find(field => rosterVisible.value.includes(field))
  return first ? [[first,group.name]] : []
})))
watch(() => form.value.department_id, (next, before) => {
  if (isEmployee && next !== before && before != null) delete form.value.position_id
})
const personalGradeEdited = ref(false)
function updateField(field:string, value:unknown) {
  form.value[field] = value
  if (isManualExpense && field==='project_id') {
    if (value) form.value.bearer_code='PROJECT'
    else if (expenseTargets.value.includes('COMPANY')) form.value.bearer_code='COMPANY'
  }
  if (isManualExpense && field==='bearer_code') {
    if (value!=='PROJECT') delete form.value.project_id
    if (value!=='DEPARTMENT') delete form.value.department_id
    if (value==='ROOMS') {
      form.value.expense_subject='RENT_UTILITIES_RENOVATION'
      form.value.project_detail='RENT'
      form.value.rent_rooms ??= [{number:'',use:'PROJECT'}]
    }
  }
  if (isManualExpense && field==='expense_subject' && value!=='RENT_UTILITIES_RENOVATION' && form.value.bearer_code==='ROOMS') {
    form.value.bearer_code=expenseTargets.value.includes('COMPANY') ? 'COMPANY' : undefined
    delete form.value.project_detail
  }
  if (field === 'position_grade_level') personalGradeEdited.value = true
}

function applyIntervalScreenshot(rows:ScreenMetric[],reference:string){
  for(const row of rows)if(['gmv','ad_spend'].includes(row.key) && fields.value.includes(row.key))updateField(row.key,row.value)
  if(fields.value.includes('source_reference') && !form.value.source_reference)updateField('source_reference',reference)
}
watch(() => form.value.position_id, (positionId) => {
  personalGradeEdited.value = false
  if(!isEmployee || !['create','rehire','transfer'].includes(action.value) || !fields.value.includes('position_grade_level')) return
  const position = choices.value[relations.position_id]?.find(item => item.value === positionId)
  const originalGrade = current.value?.position_grade_level
  const transferGrade = action.value === 'transfer' && Number.isInteger(originalGrade) ? originalGrade : undefined
  if(!position) { delete form.value.position_grade_level; return }
  const samePosition = action.value === 'transfer' && current.value?.position_id === positionId
  form.value.position_grade_level = samePosition ? transferGrade : position.defaultGrade ??
    (position.defaultGrade === null ? transferGrade : undefined)
})
function fieldChoices(field:string) {
  // 候选加载时保留同一个下拉控件，避免录入过程中将数字框替换掉。
  if (choiceBusy.value && relations[field]) return []
  const items = choices.value[relations[field]]
  if (registeringHire.value && !items && relations[field]) return []
  if (isManualExpense && ['project_id','department_id'].includes(field)) return items ?? []
  if (isEmployee && field === 'position_id') return items?.filter(item => item.department == null || item.department === form.value.department_id)
  if (isEmployee && field === 'manager_employee_id') return items?.filter(item => item.value !== current.value?.employee_id)
  return items
}
function fieldOptions(field:string) {
  if (isManualExpense && field==='bearer_code') {
    const codes = expenseTargets.value
    return Object.fromEntries(codes.map(value=>[value,String(display('bearer_code',value))]))
  }
  return isMember && field==='role_code' ? roomMemberRoles : activeSpec.value?.options?.[field]
}
const openingProject = computed(() => isProject && action.value==='create')
const canStaff = computed(()=>openingProject.value && form.value.opening_status!=='ENDED' &&
  (form.value.ends_on ? datedStaffDepartments.value : staffDepartments.value).includes(form.value.department_id))
const openingHosts = computed<number[]>(()=>form.value.host_ids ?? [])
watch(()=>[canStaff.value, form.value.department_id, !!form.value.room_ids?.length], ([allowed, , hasRooms], previous)=>{
  if(!allowed || !hasRooms || previous[1]!==form.value.department_id) roomStaff.value=[]
})
const visibleFields = computed(() => openingProject.value ? fields.value.filter(key =>
  key.startsWith('target_') === (openingStep.value===2) && (!commissionKinds.includes(key) || key===commissionField.value)) : rosterForm.value ? rosterVisible.value :
  isManualExpense ? fields.value.filter(key => (key !== 'project_id' || form.value.bearer_code === 'PROJECT'
    || (form.value.bearer_code === 'COMPANY' && expenseTargets.value.includes('PROJECT')))
    && (key !== 'department_id' || form.value.bearer_code === 'DEPARTMENT')
    && (key !== 'project_detail' || form.value.bearer_code !== 'ROOMS')
    && (key !== 'rent_rooms' || form.value.bearer_code === 'ROOMS')) :
  isRelease ? fields.value.filter(key=>!['date_to','shift_revisions'].includes(key)) :
  isShift && action.value==='create' ? fields.value.filter(key => {
    if (key==='second_host_id') return shiftShareFields.every(share=>fields.value.includes(share))
    return !shiftShareFields.includes(key) || !!form.value.second_host_id
  }) : fields.value)
const openingHeadings:Record<string,string> = {name:'基础信息',leader_id:'项目人员',starts_on:'周期与考核',base_service_fee:'收费约定'}
// 工资查询按确认应发展示综合收入，财务开票等台账沿用各自的金额名称。
const payrollAmountLabels: Record<string,string> = {
  gross_amount:'综合收入（应发）', net_amount:'实发金额',
  employee_month_gross:'个人整月综合收入', employee_month_net:'个人整月实发合计',
}
const violationGuidance:Record<string,string> = {
  '1':'首次警告，不停播。', '2':'同一考核点重复违规，给予警告。',
  '3':'停播 10 分钟。', '4':'下链接 24 小时。',
  '5':'请按平台通知及已登记的责任依据核对停播或业绩处置。',
  '6':'请核对长期停播及专项处理的原始依据。',
}
const violationLabels:Record<string,string> = {
  cumulative_count:'累计次数',registered_count:'登记时累计次数',participant_id:'责任人实播参与段',supersedes_id:'上一版原单编号',
  participant_label:'责任人及班次',review_note:'复核意见',
  occurred_at:'发生时间（北京时间）', occurrence_count:'本次违规次数', level_code:'违规等级',
  assessment_point:'考核点', description:'事实说明', source_reference:'原始依据',
  action_code:'实际处理', stop_duration_minutes:'停播分钟数', restriction_ends_at:'限制截止时间（北京时间）',
  treatment_note:'处理说明', correction_reason:'更正原因',
}
const fieldLabel=(key:string)=> (openingProject.value && key==='name' ? '项目名称' : undefined)
  ?? (isDepartment && key==='name' ? '部门名称' : undefined)
  ?? (isDepartment && key==='code' ? '部门编码' : undefined)
  ?? (isPosition && key==='name' ? '岗位名称' : undefined)
  ?? (isManualExpense ? expenseLabels[key] : undefined)
  ?? (props.resource.menu==='pm.violation.menu.manage' ? violationLabels[key] : undefined)
  ?? (isPayroll ? payrollAmountLabels[key] : undefined)
  ?? (props.resource.menu==='finance.invoice.menu.list' ? invoiceLabels[key] : undefined)
  ?? (isProjectIncome ? projectIncomeLabels[key] : undefined)
  ?? (isBudget ? budgetLabels[key] : undefined)
  ?? (isManualAdjustment ? adjustmentLabels[key] : undefined)
  ?? (isPayrollRun && key==='period_month' ? '工资所属月' : undefined)
  ?? (isWageEntry ? wageEntryLabels[key] : undefined)
  ?? (isRoiPlan && key==='valid_to' ? '截止日期（不含当日）' : labels[key]) ?? key

// 提交后持续按本次可见字段重新核对，切换用工类型或证件后，隐藏项不再阻止提交。
const hireCheck = computed(() => registeringHire.value ? checkHire(form.value, rosterVisible.value, fieldLabel) : undefined)
const hireErrors = computed(() => hireAttempted.value ? hireCheck.value?.errors : undefined)
const invalidHireFields = computed(() => Object.keys(hireErrors.value ?? {}))
function locateHireField(field:string) {
  const input = document.getElementById('business-'+field)
  input?.focus({preventScroll:true})
  input?.closest('.ant-form-item')?.scrollIntoView({block:'center'})
}
// 收入按业务月，回款按所选截至日。单笔到账总额在到账原单中读取。
const projectIncomeLabels:Record<string,string> = {
  row_number:'序号', period_month:'业务月份', department_name:'部门', project_name:'项目名称', project_code:'项目编号', planned_gsv:'规划 GSV',
  actual_gsv:'实际 GSV', planned_settlement:'规划结款', actual_settlement:'实际结款', penalty_amount:'当月扣罚',
  recognized_income:'确认收入', income_status:'收入状态', received_amount:'已回款（净核销）', remaining_amount:'剩余应收',
  invoice_status:'开票状态', effective_invoice_amount:'关联结算有效开票净额', remaining_invoice_amount:'剩余应开',
  independent_invoice_amount:'独立开票净额', issued_on:'实际开票日', settlement_no:'结算单号',
  payment_status:'回款情况', source_type:'来源类型', source_id:'来源编号', document_no:'原单号', revision_no:'版本',
  source_version:'来源版本', source_line:'原单行号', submitted_on:'提交日期', source_reference:'原单依据',
  receivable_id:'应收编号', settlement_feedback_id:'关联结算编号', effective_on:'生效日期', amount:'本次金额',
}
const projectIncomeAmounts = new Set(['planned_gsv','actual_gsv','planned_settlement','actual_settlement',
  'penalty_amount','recognized_income','received_amount','remaining_amount','effective_invoice_amount','remaining_invoice_amount','independent_invoice_amount'])
// 色彩只辅助已经授权的状态文字，未识别或已脱敏的值不做状态推断。
const stateTones: Record<string,string> = {
  ACTIVE:'positive', APPROVED:'positive', CONFIRMED:'positive', PUBLISHED:'positive',
  ONGOING:'info', FINANCE:'pending', GENERAL:'pending', DEPARTMENT:'pending', LEADER:'pending',
  PENDING:'pending', INCOMPLETE:'pending', RETURNED:'pending',
  REJECTED:'danger', VOID:'danger', DISCARDED:'danger', CANCELLED:'danger',
}
// 台账中的业务分类仅标记明确返回的枚举。同一角色在花名册、项目和排班用色一致。
const categoryTones: Record<string,Record<string,string>> = {
  employment_type_code:{REGULAR:'positive',PROBATION:'pending',INTERN:'info',PART_TIME:'violet'},
  role_code:{HOST:'violet',CONTROL:'positive'},
  personnel_group_code:{HOST:'violet',CONTROLLER:'positive',PM:'info',UNRESOLVED:'pending'},
  entry_kind:{REWARD:'positive',PENALTY:'danger',OTHER_PENALTY:'danger'},
  aging_bucket:{CURRENT:'info',SETTLED:'positive',DAYS_01_30:'pending',DAYS_31_60:'pending',DAYS_61_90:'danger',DAYS_91_PLUS:'danger'},
}
function cellTone(key:string, value:unknown) {
  if (value == null || value === '***' || value === '') return
  if (categoryTones[key]) return categoryTones[key][String(value)]
  if (key === 'overdue_days' && typeof value === 'number' && value > 0) return value > 60 ? 'danger' : 'pending'
  if (key === 'status_code') return stateTones[String(value)] ?? 'neutral'
  if (typeof value !== 'boolean') return
  if (key === 'is_active' || key === 'is_effective') return value ? 'positive' : 'neutral'
  if (key === 'requires_source_review' || key === 'needs_review') return value ? 'pending' : 'positive'
}

// 新增的撤销入口与原有应收、回款的作废动作使用同一命令，按业务页区分提示。
const isSettlementIncome = props.resource.menu === 'finance.income.menu.list'
const supportsWithdrawal = isWageEntry || isManualAdjustment || isManualExpense || isSettlementIncome
const withdrawing = computed(() => supportsWithdrawal && action.value === 'void_draft')
function displayedValue(key:string, value:unknown) {
  if (supportsWithdrawal && key==='status_code' && value==='VOID') return '已撤销'
  if (isProjectIncome && projectIncomeAmounts.has(key)) return formatDecimal(value, {grouping:true})
  return display(key, value)
}
// 直播间编号和状态是短值。给这两列保留稳定比例，名称使用其余空间并可换行。
const roomColumnWidths:Record<string,string> = {room_code:'21%',is_active:'17%'}
function reimbursementParty(row: Row, key: 'department_id' | 'applicant_id') {
  const name = row[key === 'department_id' ? 'department_name_snapshot' : 'applicant_name_snapshot']
  return namedParty(row,key,name)
}
function namedParty(row: Row, key: string, name: unknown) {
  const id = row[key]
  if (typeof name === 'string' && name && name !== '***') return name
  return Number.isSafeInteger(id) ? '编号 ' + id : displayedValue(key, id ?? name)
}
function visibleColumn(key:string) {
  if (isReimbursement && (key==='department_id' || key==='applicant_id')) {
    const name = key==='department_id' ? 'department_name_snapshot' : 'applicant_name_snapshot'
    return rows.value.some(row => Object.hasOwn(row, key) || Object.hasOwn(row, name))
  }
  if (isMonthMetric && key === 'project_id' && rows.value.every(row => typeof row.project_name === 'string')) return false
  if (isProjectIncome && ['received_amount','remaining_amount'].includes(key)) return false
  if (isProjectIncome && key==='payment_status') return rows.value.some(row=>
    ['received_amount','remaining_amount','payment_status'].some(k=>Object.hasOwn(row,k)))
  return rows.value.some(row=>Object.hasOwn(row,key))
}
const listedFields = computed(() => {
  if (props.resource.path==='/pm/labor-shares') return props.resource.columns.filter(k=>!['project_id','revision_no','cost_version'].includes(k))
  if (isAttribution) return ['participant_id','venue','session_metric_id','personal_gmv','personal_gsv','personal_ad_spend','status_code']
  if(isProjectIncome && endMonth.value) return ['period_month', ...props.resource.columns]
  if(isPayroll && payrollFilter.value.project_id) return [...props.resource.columns,'employee_month_gross','employee_month_net']
  return props.resource.columns
})
const identityTitles:Record<string,string>={participant_id:'员工 / 当班角色',venue:'品牌 / 直播间',session_metric_id:'业务日期 / 经营区间',project_room_id:'品牌 / 直播间',planned_shift_id:'来源排班',settlement_feedback_id:'关联结算单'}
// 每本台账独立指定业务首列。始终从当前可见列里选择，完整视图保留原有字段。
const pageLayouts: Partial<Record<string, { list:string; first:string[]; phone?:string[]; wide?:string[] }>> = ledgerLayouts
const pageLayout = computed(() => pageLayouts[props.resource.path])
const readableKeys = computed(() => listedFields.value.filter(k=>k==='venue'?rows.value.some(r=>locationText(r)):visibleColumn(k)))
const priorityKeys = computed(() => pageLayout.value?.first.filter(k=>readableKeys.value.includes(k)) ?? [])
const chooseAll = ref<boolean>()
const phoneKeys = computed(() => pageLayout.value?.phone?.filter(k=>readableKeys.value.includes(k)) ?? [])
const hasPhoneView = computed(() => compact.value && phoneKeys.value.length > 0)
const canChooseColumns = computed(() => hasPhoneView.value || (priorityKeys.value.length > 0 && readableKeys.value.length > priorityKeys.value.length && readableKeys.value.length > 6 && !(isAttribution && compact.value)))
const sessionLedger = ['/pm/live-sessions','/pm/participants'].includes(props.resource.path)
const allShown = computed(() => !canChooseColumns.value || (chooseAll.value ?? (!compact.value && !sessionLedger)))
const phoneView = computed(() => hasPhoneView.value && !allShown.value)
const orderedKeys = computed(() => allShown.value
  ? [...priorityKeys.value, ...readableKeys.value.filter(k=>!priorityKeys.value.includes(k))]
  : phoneView.value ? phoneKeys.value : priorityKeys.value)
function listColumnTitle(k:string) {
  return sourceTitle(props.resource.path,k) ?? ((isAttribution || ['project_room_id','planned_shift_id','settlement_feedback_id'].includes(k) ? identityTitles[k] : undefined) ?? fieldLabel(k))
}
const columns = computed(() => orderedKeys.value.map(k=>({
  title:listColumnTitle(k), customCell:()=>({'data-label':listColumnTitle(k)}),
  dataIndex:k, key:k, className:'field-'+k+(pageLayout.value?.wide?.includes(k)?' full-field':''), width:isRoom ? roomColumnWidths[k] : undefined,
  align:isProject && k==='health_code' && !phoneView.value ? 'center' as const
    : (/(?:^|_)(?:amount|balance|cost|gmv|gsv|total)$/.test(k) || ['month_cash','month_income','month_invoiced','month_applied','received_unbilled'].includes(k))
    || (isMonthMetric && ['total_gmv','total_ad_spend','final_gsv','implied_refund_rate'].includes(k))
    || (isPayroll && Object.hasOwn(payrollAmountLabels,k)) || (isProjectIncome && projectIncomeAmounts.has(k))
    || (isBudget && k.startsWith('target_')) ? 'right' as const : undefined,
})))
const liveLedgers = ['pm.live_session','pm.participant','pm.live_interval','pm.attribution']
const hasDetail = props.resource.system === 'finance' || isProject || isEmployee || props.resource.menu==='pm.violation.menu.manage'
  || liveLedgers.some(code=>props.resource.menu===code+'.menu.manage')
const actionColumn = computed(() => rows.value.some(r => Number.isSafeInteger(r.id) && (hasDetail || r.actions?.length)))
const tableColumnsWithActions = computed(() => actionColumn.value ? [...columns.value,{
  key:'operation',title:'操作',dataIndex:'operation',className:'ledger-operation',
  fixed:'right' as const,
  width:isRoom ? '1%' : compact.value ? 84 : undefined,
}] : columns.value)
const title = computed(() => action.value === 'create' ? props.resource.createLabel : activeSpec.value?.label ?? commandNames[action.value] ?? '')
const objectLabel = (row:Row) => isBudget
  ? [row.project_name ?? ('项目 #'+row.project_id), display('period_month', row.period_month), '目标版本 '+row.revision_no].join(' · ')
  : isMember || isShift || props.resource.menu==='pm.project_room.menu.manage'
    ? [row.object_context?.project_name ?? row.project_name, row.object_context?.room_name, row.object_context?.employee_name,
      row.role_code && display('role_code',row.role_code), row.business_date, row.shift_code, '#'+row.id].filter(Boolean).join(' · ')
  : row.name ?? row.full_name ?? row.voucher_no ?? row.receivable_no ?? row.settlement_no ?? row.financial_record_key ?? row.invoice_no ?? ('#'+row.id)
const removalLabel:Record<string,string>={delete:'确认删除',discard:'删除草稿',void:'确认作废',void_draft:'确认作废'}
const memberDay = new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'})
function memberState(row:Row) {
  if(row.status_code!=='CONFIRMED') return display('status_code',row.status_code)
  const date=memberDay.format(new Date())
  if(row.valid_to && row.valid_to<=date) return '已结束'
  if(row.valid_from && row.valid_from>date) return '待生效'
  return row.valid_from && row.valid_to!==undefined ? '生效中' : '已确认'
}
function rowButtons(row:Row) {
  if (!Number.isSafeInteger(row.id)) return []
  const buttons = (row.actions as string[] ?? []).flatMap(key => {
    if (key === 'start_invoice' && !session.menus.some(m=>m.code==='finance.invoice.menu.list')) return []
    const label = actions[key]?.label ?? commandNames[key]
    return label ? [{key,label,danger:actions[key]?.danger}] : []
  })
  if (hasDetail && !buttons.some(b=>actions[b.key]?.detail)) buttons.unshift({key:'detail',label:isProject ? '查看项目详情' : isProjectIncome ? '查看依据' : '查看详情',danger:false})
  if (row.can_view_funnel === true) buttons.unshift({key:'funnel', label:'高阶指标', danger:false})
  if (isAttendance && row.has_feishu_evidence) buttons.unshift({key:'feishu_evidence',label:'查看打卡明细',danger:false})
  if (isShift && ['REVIEW_REQUIRED','BLOCKED'].includes(row.staffing_status)) {
    buttons.unshift({key:'staffing-review',label:row.staffing_status==='BLOCKED' ? '核对任职' : '复核任职',danger:false})
  } else if (isShift && canCreate.value && row.pending_change_id===null && ['DRAFT','PUBLISHED'].includes(row.status_code)
    && row.business_date && row.base_revision_no && row.project_room_id && row.planned_start_at && row.planned_end_at) {
    buttons.splice(1,0,{key:'repeat',label:'复用排班',danger:false})
  }
  return buttons
}
// 月份来自实际返回的项目行；单月旧响应未提供该字段时沿用单月查询上下文。
function incomeMonthOf(row:Row) {
  return typeof row.period_month === 'string' ? row.period_month.slice(0,7) : periodMonth.value
}
function ledgerRowKey(row:Row) {
  if (isProjectIncome && endMonth.value && row.id != null) return incomeMonthOf(row) + ':' + row.id
  return row.id ?? rows.value.indexOf(row)
}
const accountBinding = ref<{assignment:number; employee:string; mode:'bind_account'|'unbind_account'}>()
const withdrawal = ref<{assignment:number; employee:string; number:string}>()
const shiftReview = ref<{shift:number; pending:number; decision:'approve'|'reject'}>()
const shiftReplacement = ref<{shift:number;label:string}>()
const staffingShift = ref<{shift:number;label:string}>()
const repeatShift = ref<{shift:number;label:string;day:string}>()
function withdrawalSaved() {
  withdrawal.value=undefined
  message.success('误建入职已撤销，原工号已保留')
  refreshList()
}
function bindingSaved() {
  accountBinding.value=undefined
  message.success('账号关联已更新')
  refreshList()
}
async function selectAction(cmd:string,row:Row) {
  if(isAttendance && cmd==='feishu_evidence'){await feishu.value?.showEvidence(row.id);return}
  if (isShift && cmd==='staffing-review') {
    staffingShift.value={shift:row.id,label:objectLabel(row)}
    return
  }
  if (isShift && cmd==='repeat') {
    repeatShift.value={shift:row.id,label:objectLabel(row),day:row.business_date}
    return
  }
  if (isShift && cmd==='replace_person') {
    shiftReplacement.value={shift:row.id,label:[row.project_name,row.business_date,row.shift_code].filter(Boolean).join(' · ')}
    return
  }
  if (isShift && (cmd==='approve' || cmd==='reject')) {
    shiftReview.value = {shift:row.id, pending:row.pending_change_id, decision:cmd}
    return
  }
  if (props.resource.menu==='pm.close_review.menu.manage' && cmd==='close_month') {
    closingProject.value = {version:row.id, month:String(row.period_month).slice(0,7)}
    return
  }
  if (props.resource.menu==='pm.close_review.menu.manage' && cmd==='register_cost') {
    costProject.value = {version:row.id, month:String(row.period_month).slice(0,7)}
    return
  }
  if (cmd==='funnel') { funnelSession.value=row.id; return }
  if (cmd==='operating_day') { operatingShift.value=row.id; return }
  if (isEmployee && cmd==='withdraw_hire') {
    withdrawal.value={assignment:row.id, employee:row.full_name, number:row.employee_no}
    return
  }
  if (isEmployee && (cmd==='bind_account' || cmd==='unbind_account')) {
    accountBinding.value={assignment:row.id,employee:[row.full_name,row.employee_no].filter(Boolean).join(' · ') || objectLabel(row),mode:cmd}
    return
  }
  if (isProject && cmd==='detail') { openProject(row.id,'overview'); return }
  if (cmd==='start_invoice') {
    await router.push({path:'/finance/invoices', query:{settlement_feedback_id:String(row.id),
      project_id:String(row.project_id), period_month:String(row.business_period_month).slice(0,7)}})
    return
  }
  if (cmd==='detail' || actions[cmd]?.detail) return showDetail(row)
  if (cmd==='print_original') {
    try { await openInvoiceOriginal(props.resource.api+row.id+'/original/') } catch (reason) { message.error(reason instanceof Error ? reason.message : errorMessage(reason)) }
    return
  }
  open(cmd,row)
}
let generation = 0, formGeneration = 0, detailGeneration = 0, key = ''

function incomePeriodError() {
  const start = periodMonth.value, end = endMonth.value
  if (end && !start) return '请选择所属月份作为区间起点。'
  for (const value of [start, end]) {
    if (value && (!/^\d{4}-(0[1-9]|1[0-2])$/.test(value) || value < '1000-01' || value > '9999-11')) {
      return '请选择 1000 年 1 月至 9999 年 11 月之间的月份。'
    }
  }
  if (end && end < start) return '结束月份不能早于所属月份。'
  const index = (month:string) => Number(month.slice(0,4)) * 12 + Number(month.slice(5))
  // 从其他看板直接进入时还未收到本岗位的查询上限；首次请求仍由后端校验期间与授权。
  if (end && incomeOptions.value && index(end) - index(start) + 1 > maxIncomeMonths.value) {
    return '一次最多查询 ' + maxIncomeMonths.value + ' 个月（含首尾月）。'
  }
  return ''
}

/** 将查询成功的台账条件写回当前历史记录，刷新、返回、侧栏链接都使用同一期间。 */
function saveIncomeLocation(params:URLSearchParams) {
  if (route.path !== props.resource.path) return
  const query = Object.fromEntries(params)
  delete query.period_month
  if (periodMonth.value) query.start_month = periodMonth.value
  if (query.page === '1') delete query.page
  if (query.page_size === '20') delete query.page_size
  const location = {path:route.path, query}
  if (router.resolve(location).fullPath !== route.fullPath) void router.replace(location)
}

const listQuery = useLatestQuery()
async function load(target = page.value, background = false) {
  const signal = listQuery.begin()
  target = Math.max(1, target)
  const token = ++generation
  refreshing.value = background
  refreshWarning.value = ''
  const previousCreateFields = allowed.value
  if (!background) {
    updated.value = ''
    loading.value = true; error.value = ''; rows.value = []; createAllowed.value = false; total.value = 0
  }
  try {
    if (isProjectIncome) {
      const invalidPeriod = incomePeriodError()
      if (invalidPeriod) { error.value = invalidPeriod; return }
    }
    const query = new URLSearchParams({ page_size: isPosition ? '100' : String(pageSize.value), page: String(target) })
    if (isDepartment) query.set('hierarchy','1')
    if (liveLedgers.some(code => props.resource.menu === code + '.menu.manage')) query.set('recent','1')
    if (pendingOnly.value) query.set('pending_approval','1')
    if (budgetProject.value) query.set('project_id', String(budgetProject.value))
    if (props.resource.supportsPeriodFilter && periodMonth.value) query.set('period_month', periodMonth.value)
    if (isManualExpense && canFindVoucher.value && voucherNumber.value.trim()) query.set('voucher_no',voucherNumber.value.trim())
    if ((isReceivable || isProjectIncome) && asOf.value) query.set('as_of', asOf.value)
    if (isProjectIncome) {
      if (endMonth.value) query.set('end_month',endMonth.value)
      if (incomeFilter.value.projectName) query.set('project_name',incomeFilter.value.projectName)
      if (incomeFilter.value.department) query.set('department_id',incomeFilter.value.department)
      for (const key of statusKeys) if (incomeFilter.value[key]) query.set(key,incomeFilter.value[key])
    }
    if (isEmployee || isPayroll) for (const [field,value] of Object.entries(isPayroll ? payrollFilter.value : rosterFilter.value)) query.set(field,value)
    if (isMonthMetric) for (const [field,value] of Object.entries(metricFilter.value)) query.set(field,value)
    if (isShift) for (const [field,value] of Object.entries(shiftFilter.value)) query.set(field,value)
    if (isAttendance) for (const [key, value] of Object.entries(attendanceFilter.value)) query.set(key, value)
    if (fromPayrollWorkspace.value) applyPayrollContext(query)
    if (isManualAdjustment) for (const [key, value] of Object.entries(adjustmentFilter.value)) query.set(key, value)
    let result:Page
    if(monthWorkspaceSource.value){
      const record=await selectedMonthRecord(signal)
      if(!record){
        if(token===generation){rows.value=[];total.value=0;error.value='该原单与所选品牌或结算月不匹配，请返回项目月结工作台重新选择。'}
        return
      }
      result={count:1,results:[record],next:null,previous:null}
    }else result=await readQuery<Page>(props.resource.api + '?' + query,signal)
    if (token !== generation) return
    violationEntry.value=result.register_violation===true;violationRules.value=result.view_violation_rules===true
    canCountShare.value=result.count_share===true
    canManageShare.value=result.manage_share===true
    chooseShareDepartments.value=result.choose_departments===true
    if (isPayroll) payrollFields.value = result.filter_fields ?? []
    if (isManualExpense) {
      expenseMonthFilter.value = result.filter_fields?.includes('period_month') === true
      canFindVoucher.value = result.filter_fields?.includes('voucher_no') === true
      expenseBearers.value = result.capabilities?.expense_bearers ?? []
    }
    if (isAttendance){
      attendanceFields.value=result.filter_fields??[];canSyncFeishu.value=result.sync_feishu===true
      canPreviewAttendanceFile.value=result.preview_file===true
    }
    if (isManualAdjustment) {
      adjustmentFields.value = result.filter_fields ?? []
      for (const key of Object.keys(adjustmentDraft.value)) {
        if (!adjustmentFields.value.includes(key)) delete adjustmentDraft.value[key]
      }
    }
    if (isShift) shiftFields.value = result.filter_fields ?? []
    if (isMonthMetric) {
      metricFields.value = result.filter_fields ?? []
      metricPageTotal.value = result.gmv_page_total
      metricTotals.value = result.filter_totals
    }
    if (isBudget) budgetMonthFilter.value = result.filter_fields?.includes('period_month') === true
    if (isProjectIncome) {
      maxIncomeMonths.value = result.max_range_months ?? 0
      incomeOptions.value = result.filter_options
      incomeStatuses.value = result.status_filters ?? {}
      for (const key of statusKeys) if (!incomeStatuses.value[key]) incomeDraft.value[key]=''
      const validDepartment = (id:string) => !id || incomeDepartments.value.some(choice => choice.value === id)
      if (!incomeOptions.value?.project_name) incomeDraft.value.projectName = ''
      if (!validDepartment(incomeDraft.value.department)) incomeDraft.value.department = ''
      if ((incomeFilter.value.projectName && !incomeOptions.value?.project_name) || !validDepartment(incomeFilter.value.department)
        || statusKeys.some(key=>incomeFilter.value[key] && !incomeStatuses.value[key]?.[incomeFilter.value[key]])) {
        // 权限或月末项目变化后，避免将更大范围的数据误作原条件的结果。
        page.value = 1; rows.value = []; total.value = 0
        error.value = '原筛选条件已不可用，请调整条件或重置台账查询。'
        return
      }
    }
    if (isPosition) {
      // 按完整岗位目录分组，跨服务端分页的同一部门只出现一次。
      const positions = await allPages<Row>(props.resource.api, result, signal)
      if (token !== generation) return
      const readDepartment = session.menus.some(m => m.code === 'hr.department.menu.manage')
      const names = new Map<number, string>()
      if (readDepartment && positions.some(r => Number.isSafeInteger(r.department_id))) {
        try {
          // 岗位分组只读部门名称，使用与表单相同的轻量目录。
          const departments = await catalogChoices('/api/hr/departments/', signal)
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
      // 项目月收入台账的序号跨页连续，明细仍按真正的项目主键与月份打开。
      rows.value = isProjectIncome ? result.results.map((row, index) => ({...row, row_number:(target - 1) * pageSize.value + index + 1})) : result.results
      const month = result.results[0]?.period_month
      if (isProjectIncome && !periodMonth.value && typeof month === 'string' && /^\d{4}-\d{2}/.test(month)) {
        periodMonth.value = month.slice(0, 7)
      }
      if (isProjectIncome) saveIncomeLocation(query)
    }
    error.value = ''
    total.value = isPosition ? rows.value.length : result.count; page.value = target
    rosterImportAllowed.value = result.capabilities?.can_import === true
    invoiceBasisAllowed.value = result.capabilities?.can_view_project_basis === true
    payrollImports.value = result.capabilities?.payroll_imports ?? []
    createAllowed.value = result.capabilities?.can_create === true; allowed.value = result.capabilities?.create_fields ?? []
    staffDepartments.value = result.capabilities?.room_staff_departments ?? []
    datedStaffDepartments.value = result.capabilities?.dated_staff_departments ?? []
    updated.value = updatedTime()
    if (background && action.value && !saving.value) {
      if (action.value === 'create') {
        if (!canCreate.value || previousCreateFields.some(field => !allowed.value.includes(field))) close()
      } else if (formListRow) {
        const next = rows.value.find(row => ledgerRowKey(row) === ledgerRowKey(formListRow!))
        if (!next || !next.actions?.includes(action.value) || narrowed(formListRow, next)) {
          close()
          message.info('当前单据的可用操作已变更，请重新选择。')
        } else newerFormRow.value = JSON.stringify(formListRow) === JSON.stringify(next) ? undefined : next
      }
    }
  } catch (reason) {
    if (token === generation) {
      if (background && updated.value && temporaryFailure(reason)) {
        refreshWarning.value = '更新失败，当前显示上次读取的数据。'
        return
      }
      if (!temporaryFailure(reason)) {
        dismissDetail()
        close()
        canCountShare.value=false; canManageShare.value=false
        closingProject.value=undefined; costProject.value=undefined; teamProject.value=undefined
        withdrawal.value=undefined; accountBinding.value=undefined; shiftReview.value=undefined; shiftReplacement.value=undefined
        staffingShift.value=undefined; repeatShift.value=undefined
        operatingShift.value=undefined; funnelSession.value=undefined; pickingProject.value=undefined
      }
      updated.value = ''
      error.value = errorMessage(reason)
      if (isManualExpense && reason instanceof ApiError && [401,403].includes(reason.status)) {
        expenseMonthFilter.value=false; canFindVoucher.value=false; voucherNumber.value=''
        expenseBearers.value=[]
        periodMonth.value=''
      }
      if (isManualAdjustment && reason instanceof ApiError && [401,403].includes(reason.status)) {
        adjustmentFields.value = []
        adjustmentFilter.value = {}
        adjustmentDraft.value = {}
        page.value = 1
      }
      if (isAttendance && reason instanceof ApiError && [401, 403].includes(reason.status)) {
        attendanceFields.value = []
        canSyncFeishu.value = false
        canPreviewAttendanceFile.value = false
        attendanceFilter.value = {}
        page.value = 1
      }
      if (isBudget && reason instanceof ApiError && [401,403].includes(reason.status)) {
        budgetMonthFilter.value=false
        periodMonth.value=''
      }
      if (isMonthMetric) metricTotals.value = undefined
      if (isMonthMetric && reason instanceof ApiError && [401,403].includes(reason.status)) {
        metricFields.value = []; metricFilter.value = {}; metricPageTotal.value = undefined; page.value = 1
      }
      if (isShift && reason instanceof ApiError && [401,403].includes(reason.status)) {
        shiftFields.value = []; shiftFilter.value = {}; page.value = 1
      }
      if (isPayroll && reason instanceof ApiError && [401,403].includes(reason.status)) {
        payrollFields.value=[]; payrollFilter.value={}; page.value=1
      }
      if (isProjectIncome && reason instanceof ApiError && [401,403].includes(reason.status)) {
        incomeOptions.value = undefined
        incomeStatuses.value = {}
        // 保留用户查询边界。重新读取仍用原条件，只有显式重置才扩大到默认范围。
        maxIncomeMonths.value = 0; page.value = 1
      }
      rosterImportAllowed.value = false
      invoiceBasisAllowed.value = false
      payrollImports.value = []
      allowed.value = []; createAllowed.value = false; rows.value = []; total.value = 0
    }
  }
  finally { if (token === generation) { loading.value = false; refreshing.value = false } }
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
/** 部门和岗位下拉沿用目录可见字段，省去逐行编辑、启停、移除等操作信息。 */
async function catalogChoices(url: string, signal?: AbortSignal) {
  const firstUrl = url + '?page_size=100&choices=1'
  const first = signal ? await readQuery<ApiPage<Row>>(firstUrl, signal) : await request<ApiPage<Row>>(firstUrl)
  return allPages<Row>(url, first, signal)
}

async function loadChoices() {
  const token = ++formGeneration
  const hire = registeringHire.value
  choiceBusy.value = true
  // 方案的直播间与角色由联动选择器一起读取。
  const targets = new Set(fields.value.filter(k => !(isRoiPlan && k==='project_room_id') && !((isAttendance || isWageEntry || isPayrollRun) && k==='assignment_id')
    && !(isShift && action.value==='create' && (shiftPersonField(k) || k==='project_room_id')) && !(isInvoice && k==='settlement_feedback_id')
    && !(hire && k==='manager_employee_id') && !(isReimbursement && k==='applicant_id') && !(isDepartment && k==='parent_id'))
    .map(k=>relations[k]).filter(Boolean))
  if (fields.value.includes('lines') && writable.value.includes('line_project_id')) targets.add(relations.project_id)
  if (isManualExpense && fields.value.includes('rent_rooms') && expenseTargets.value.includes('ROOMS')) targets.add(relations.project_id)
  const result:Record<string,Choice[]> = {}
  try {
    await Promise.all([...targets].map(async path=>{
      const resource = businessResources.find(r=>r.path === path)
      const expenseChoice = isManualExpense && ((path===relations.project_id && expenseTargets.value.some(code=>['PROJECT','ROOMS'].includes(code)))
        || (path===relations.department_id && expenseTargets.value.includes('DEPARTMENT')))
      // 目录读权和侧栏菜单独立。岗位可只读下拉所需的部门、项目和人员，接口仍按账号范围投影。
      const relatedChoice = (props.resource.menu === 'finance.receipt.menu.list' && path === relations.project_id)
        || (isProject && [relations.department_id, relations.client_id, relations.room_ids, relations.employee_id].includes(path))
        || (isMember && path === relations.employee_id)
      if (!resource || (isAttribution && ['/pm/participants','/pm/live-intervals'].includes(path))
          || (!expenseChoice && !relatedChoice && !session.menus.some(m=>m.code === resource.menu))) return
      try {
        // 已被更正的旧凭据也可能保留已确认状态，候选按服务端有效版本查询并沿其分页链接继续读取。
        const allocationReceipts = allocating.value && path===relations.receipt_id
        let first = path === '/finance/income' || allocationReceipts
          ? await request<ApiPage<Row>>(resource.api + '?current=1&page_size=100') : undefined
        if(fromPayrollWorkspace.value && ['/hr/payroll-runs','/hr/employee-costs'].includes(path)){
          const query=new URLSearchParams({page_size:'100'})
          applyPayrollContext(query)
          first=await request<ApiPage<Row>>(resource.api+'?'+query)
        }
        const items = path === relations.department_id || path === relations.position_id
          ? await catalogChoices(resource.api)
          : await allPages<Row>(resource.api, first)
        const seen = new Set<number>()
        result[path] = items.flatMap(row=>{
          // 优先按已获准读取的项目及状态筛选到账凭据，核销服务还会校验具体有效版本。
          if (allocationReceipts && Number.isSafeInteger(current.value?.project_id) && Number.isSafeInteger(row.project_id)
              && row.project_id!==current.value?.project_id) return []
          const id = row[fields.value.includes('assignment_id') && path === '/hr/employees' ? 'id' : resource.identity ?? 'id']
          if (!Number.isSafeInteger(id) || seen.has(id)) return []
          if (budgetProject.value && path===relations.project_id && id!==budgetProject.value) return []
          if (isEmployee && [relations.position_id,relations.department_id].includes(path) && row.is_active === false) return []
          if (isReimbursement && path===relations.department_id && row.is_active === false) return []
          const defaultGrade = path === relations.position_id && (Number.isInteger(row.default_grade_level) || row.default_grade_level === null)
            ? row.default_grade_level : undefined
          seen.add(id); return [{ value:id, label:businessOption(path,row) ?? choiceLabel(row,id), department:row.department_id, defaultGrade }]
        })
      } catch (reason) {
        // 入职表单逐个提示不可用目录，保留成功加载的选项，禁止退回手填编号。
        if (!hire && !(reason instanceof ApiError && reason.status === 403)) throw reason
      }
    }))
    if (token===formGeneration) {
      choices.value=result
    }
  } catch (reason) { if (token===formGeneration) formError.value = errorMessage(reason) }
  finally { if (token===formGeneration) choiceBusy.value = false }
}

async function open(kind:string, row?:Row) {
  newerFormRow.value = undefined
  hireAttempted.value = false
  formListRow = row && rows.value.find(item => item === row || (item.id === row.id && item.actions?.includes(kind)))
  payableLineReady.value = false
  cumulativeMode.value = isLiveInterval && kind === 'revise' && row?.reading_mode === 'CUMULATIVE'
  cumulative.value = emptyCumulative()
  current.value = row; action.value = kind; key = crypto.randomUUID(); form.value = {}; formError.value = ''; choices.value = {}; rosterOriginal.value = {}
  if (isManualExpense && kind==='create' && fields.value.includes('bearer_code')) {
    form.value.bearer_code=expenseTargets.value.includes('COMPANY') ? 'COMPANY' : expenseTargets.value[0]
  }
  if (isBudget && kind === 'create') {
    const currentMonth = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit'}).format(new Date())
    const [year, month] = currentMonth.split('-').map(Number)
    form.value.period_month = periodMonth.value || new Date(Date.UTC(year, month, 1)).toISOString().slice(0, 7)
    if (budgetProject.value) form.value.project_id = budgetProject.value
  }
  if (isAttendance && kind === 'create' && attendanceFilter.value.period_month) {
    form.value.period_month = attendanceFilter.value.period_month
  }
  if(fromPayrollWorkspace.value && kind==='create' && (isAttendance || isPayrollRun))form.value.period_month=scopeMonth.value
  if (openingProject.value) {
    openingStep.value=1
    roomStaff.value=[]
    commissionField.value=commissionKinds.find(k=>fields.value.includes(k)) ?? ''
    if (fields.value.includes('opening_status')) form.value.opening_status='ONGOING'
    form.value.target_month=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit'}).format(new Date())
  }
  suggestedGross.value = undefined; sourceSettlementMonth.value = undefined; prefilledGross.value = undefined
  original.value=undefined; prefillBusy.value=false; prefillFailed.value=false
  if (kind==='create' && fields.value.includes('lines')) form.value.lines = [{ uiKey:crypto.randomUUID() }]
  if (fields.value.includes('attachment_count')) form.value.attachment_count = 0
  void loadChoices()
  const token=formGeneration
  const rentOriginal=isManualExpense && row?.bearer_code==='ROOMS' && ['confirm','revise'].includes(kind)
  if (!row || !(rentOriginal || activeSpec.value?.prefill || activeSpec.value?.detailPrefill)) return
  // 只能回填本次动作获准写入的明文；脱敏值不能作为编辑输入再提交。
  prefillBusy.value=true
  try {
    const values=rentOriginal || activeSpec.value?.detailPrefill || cumulativeMode.value ? await request<Row>(props.resource.api+row.id+'/') : row
    if (token!==formGeneration) return
    if (rentOriginal && (!Array.isArray(values.rent_rooms) || !values.actions?.includes(kind))) throw new Error('当前无法核对完整房号，请关闭表单并刷新费用原单。')
    // 编辑前复核详情的当前授权，避免把局部可见的费用行预填成完整原单。
    if (isReimbursement && kind === 'edit' && !values.actions?.includes('edit')) {
      prefillFailed.value=true
      formError.value='当前无法编辑完整报销单，请关闭表单并刷新台账。'
      return
    }
    if (cumulativeMode.value) {
      const source = values.cumulative
      if (!source) throw new Error('当前权限无法查看累计来源。')
      cumulative.value.series = source.series
      cumulative.value.since = source.since
      for (const field of ['gmv','ad_spend'] as const) {
        if (fields.value.includes(field) && source[field]) cumulative.value[field] = source[field]
      }
    }
    if (rosterForm.value) rosterOriginal.value = values
    for (const field of fields.value) {
      if (rosterForm.value && ['identity_type_code','employee_no'].includes(field)) continue
      if (isBudget && field==='change_reason') continue
      if ((isAttendance && field==='adjustment_reason') || (isManualExpense && field==='correction_reason')) continue
      const val=values[field]
      if (val==null || val==='***') continue
      if(field==='lines' && Array.isArray(val)) form.value.lines=val.map(line=>({...line,uiKey:crypto.randomUUID()}))
      else if(field.endsWith('_month')) form.value[field]=String(val).slice(0,7)
      else if(field.endsWith('_at')) form.value[field]=formatDateTime(val).replace(' ','T')
      else form.value[field]=val
    }
    if(values.action_version!==undefined) current.value=rentOriginal ? values : {...row,action_version:values.action_version}
  } catch(reason) { if(token===formGeneration) { prefillFailed.value=true; formError.value=errorMessage(reason) } }
  finally { if(token===formGeneration) prefillBusy.value=false }
}
function close() { ++formGeneration; action.value = ''; current.value = undefined; form.value = {}; rosterOriginal.value = {}; choices.value = {}; shiftProject.value=undefined; formListRow=undefined; newerFormRow.value=undefined }

function openIncomeAllocation(receivable:Row) {
  pickingProject.value = undefined
  void open('allocate',receivable)
}

function cleaned(field:string, value:any):any {
  if (field==='reimbursement_payment_id' && value===0) return null
  if (field==='rent_rooms') {
    const entries=value as {number:string;use:string;project_id?:number}[]
    const seen=new Set<string>()
    return entries.map(room=>{
      const number=room.number.normalize('NFKC').trim()
      if (!number) throw new Error('请填全房号。')
      if (seen.has(number.toLowerCase())) throw new Error('房号重复，请每间只登记一次。')
      seen.add(number.toLowerCase())
      if (room.use==='PROJECT' && !room.project_id) throw new Error('请给每间房选择承担项目、空置或项目待确认。')
      return room.use==='PROJECT' ? {number,use:room.use,project_id:room.project_id} : {number,use:room.use}
    })
  }
  if (field.endsWith('_ids')) {
    const ids = Array.isArray(value) ? value : String(value).split(/[,，]/).map(v=>Number(v.trim()))
    if ((!ids.length && !['adjustment_ids','performance_ids'].includes(field)) || !ids.every(id=>Number.isSafeInteger(id) && id>0)) throw new Error('编号须为正整数。')
    return ids
  }
  if (field.endsWith('_month')) return String(value) + '-01'
  if (field.endsWith('_at')) return String(value) + '+08:00'
  return typeof value === 'string' ? value.trim() : value
}
function payload(keys = fields.value) {
  const data:Row = {}
  if (withdrawing.value) {
    const reason = String(form.value[props.resource.system==='finance' ? 'correction_reason' : 'reason'] ?? '').trim()
    if (!reason || reason.length>255) throw new Error('请填写撤销原因，最多 255 个字符。')
  }
  if (isManualExpense && ['create','revise'].includes(action.value)) {
    if (form.value.bearer_code==='ROOMS' && !form.value.rent_rooms?.length) throw new Error('请至少登记一个实际房号。')
    if (form.value.bearer_code==='PROJECT' && !form.value.project_id) throw new Error('请选择承担费用的项目。')
    if (form.value.bearer_code==='DEPARTMENT' && !form.value.department_id) throw new Error('请选择承担费用的部门。')
    if ((form.value.bearer_code==='COMPANY' || ['OTHER','SALES_OTHER','MANAGEMENT_OTHER'].includes(form.value.expense_subject)
        || form.value.project_detail==='OTHER') && !String(form.value.source_reference ?? '').trim()) throw new Error('请填写支出原因或其他费用的备注。')
  }
  if (isDepartment && keys.includes('parent_id') && !departmentParentReady.value) throw new Error('请先选定上级部门。')
  if (isInvoice && action.value === 'create' && form.value.settlement_feedback_id && suggestedGross.value === undefined) {
    throw new Error('请重新选择可用的结算单，或清除关联后手工开票。')
  }
  if (adjustsInvoice.value && action.value === 'create' && !fields.value.includes('initial_adjustment_reason')) {
    throw new Error('当前账号缺少首次调额理由的录入权限，请核对本次价税合计及办理权限。')
  }
  if (adjustsInvoice.value && fields.value.includes('initial_adjustment_reason') && !String(form.value.initial_adjustment_reason ?? '').trim()) {
    throw new Error(missingReason)
  }
  for (const field of keys) {
    if (cumulativeMode.value && (field === 'gmv' || field === 'ad_spend')) continue
    if (isShift && action.value==='create' && shiftShareFields.includes(field)) {
      if (!form.value.second_host_id) continue
      if (!String(form.value[field] ?? '').trim()) throw new Error('请填写两名主播各自的计划份额。')
    }
    if (openingProject.value && commissionKinds.includes(field) && field!==commissionField.value) continue
    if (field === 'initial_adjustment_reason' && action.value === 'create' && !adjustsInvoice.value) continue
    const value = form.value[field]
    if (isRelease && field==='shift_revisions' && (!Array.isArray(value) || !value.length)) throw new Error('请至少选择一个要发布的班次。')
    if (openingProject.value && field==='host_ids' && (!Array.isArray(value) || !value.length || value.length>5)) throw new Error('请选择 1 至 5 名项目主播。')
    if (isRoom && field==='room_code' && !/^(?:[1-9]|1[0-9]|20)$/.test(String(value ?? '').trim())) throw new Error('请填写 1 至 20 的直播间编号。')
    if (value === undefined || value === null || (typeof value === 'string' && !value.trim())) {
      if (optional.value.includes(field) && !(openingProject.value && field===commissionField.value)) {
        // 经办人清空原先可读的值才提交 null；受限值或旧表单省略的字段继续沿用。
        const previous = current.value?.[field]
        if (activeSpec.value?.clearable?.includes(field) && previous != null && previous !== '***') data[field] = null
        continue
      }
      throw new Error('请填写' + (activeSpec.value?.labels?.[field] ?? fieldLabel(field)) + '。')
    }
    if (field === 'lines') {
      if (expenseTotal.value.issue) throw new Error(expenseTotal.value.issue)
      data.lines = value.map((line:Row, index:number) => {
        if (!line.category_code || !line.subcategory_code) throw new Error(`请选择第 ${index+1} 行的一级和二级科目。`)
        if (line.subcategory_code === 'OTHER' && !String(line.remark ?? '').trim()) {
          throw new Error(`请在第 ${index+1} 行的其他费用备注中填写实际用途。`)
        }
        return Object.fromEntries(lineFields.filter(k => writable.value.includes('line_'+k) && line[k] !== undefined && line[k] !== null && line[k] !== '').map(k=>[k,cleaned(k,line[k])]))
      })
    } else data[field] = cleaned(field,value)
  }
  if (cumulativeMode.value) {
    const source = cumulative.value
    if (!source.since || !source.series) throw new Error('请填写累计序列和累计起点。')
    const since = action.value === 'revise' ? source.since : cleaned('since_at',source.since)
    data.source_reference = { series:source.series, since, reference:data.source_reference }
    for (const name of ['gmv','ad_spend'] as const) {
      if (!fields.value.includes(name)) continue
      const pair = source[name]
      if (!pair.opening && !pair.closing) continue
      if (!pair.opening || !pair.closing) throw new Error('请同时填写所选金额的期初和期末累计读数。')
      data[name] = { ...pair }
    }
    if (action.value === 'create' && !data.gmv && !data.ad_spend) throw new Error('请至少填写一组累计金额。')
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
  if (shiftTimeHint.value) return
  if (saving.value || newerFormRow.value || choiceBusy.value || prefillBusy.value || prefillFailed.value || awaitingPreview.value) return
  if (registeringHire.value) {
    hireAttempted.value = true
    const first = invalidHireFields.value[0]
    if (first) {
      formError.value = ''
      await nextTick()
      locateHireField(first)
      return
    }
  }
  let data:Row
  try {
    if (openingProject.value && openingStep.value===1) {
      payload(visibleFields.value)
      if (!commissionField.value) throw new Error('需要至少一种佣金约定的录入权限。')
      if (form.value.opening_status==='ENDED' && !form.value.ends_on) throw new Error('结束的项目须填写最后一个业务日。')
      if (form.value.ends_on && form.value.ends_on<form.value.starts_on) throw new Error('结束日期不能早于开始日期。')
      openingStep.value=2; formError.value=''; return
    }
    data=payload(rosterForm.value || isManualExpense ? visibleFields.value : fields.value)
    if (isEmployee && data.employee_no===currentEmployeeNo.value) delete data.employee_no
    if (canStaff.value && roomStaff.value.length) data.room_staff = roomStaff.value
    if (isEmployee && ['create','transfer','rehire'].includes(action.value) && !personalGradeEdited.value) {
      // 由服务端按任职生效日和提交时岗位取默认值，只有人工选定的岗级作为覆盖值。
      delete data.position_grade_level
    }
    if (isPosition && action.value === 'edit') {
      for (const key of ['name','default_grade_level']) {
        if (data[key] === current.value?.[key]) delete data[key]
      }
      if (!Object.keys(data).length) { close(); return }
    }
    if (rosterForm.value) {
      if (!!data.identity_type_code !== !!data.identity_number) throw new Error('登记或更换证件时请同时填写证件类型和号码。')
      if (action.value==='edit') {
        // 只提交实际修改，保留未读、脱敏及其他同事已补录的字段。
        for (const field of visibleFields.value) {
          if (field==='employee_no' || rosterGroups[3].fields.includes(field)) continue
          const previous = rosterOriginal.value[field]
          if (data[field] === previous) delete data[field]
          else if (!(field in data) && previous != null && previous !== '***') data[field] = null
        }
        if (data.demographic_source_ref && !['verified_birth_on','verified_sex'].some(k=>Object.hasOwn(data,k))) {
          // 单独更正材料索引时，只重新确认本人可读、可写且已有值的项目。
          for (const key of ['verified_birth_on','verified_sex']) {
            if (visibleFields.value.includes(key) && form.value[key] && form.value[key]!=='***') data[key]=form.value[key]
          }
        }
        if (!Object.keys(data).length) { close(); return }
      }
      if (['verified_birth_on','verified_sex'].some(k=>Object.hasOwn(data,k)) && !String(data.demographic_source_ref||'').trim())
        throw new Error('请填写核验材料索引，以便回查出生日期或性别的依据。')
      for (const field of ['mobile','emergency_contact_phone']) {
        if (data[field] && !isMainlandMobile(String(data[field]).trim())) {
          throw new Error(fieldLabel(field)+'请填写 11 位中国大陆手机号。')
        }
      }
    }
  } catch (reason) { formError.value = reason instanceof Error ? reason.message : '请核对表单。'; return }
  saving.value=true; formError.value=''
  try {
    // 项目月收入行只负责定位原单。核销动作、幂等键和服务端金额校验沿用正式应收。
    const api = allocating.value ? '/api/finance/receivables/' : props.resource.api
    const url = action.value === 'create'
      ? api + (cumulativeMode.value ? 'cumulative/' : '')
      : api + current.value!.id + '/' + action.value + '/'
    if(action.value==='attach_original'){
      if(!original.value) { formError.value='请选择实际发票原件。'; return }
      await uploadInvoiceOriginal(props.resource.api+current.value!.id+'/original/',original.value)
    } else if (isProject && action.value==='create') {
      const id = await createProject(data,key)
      if (id !== undefined) openProject(id,'overview')
    } else {
      const useRequestKey = props.resource.system === 'pm' || (isManualAdjustment && action.value === 'create')
      await request(url, 'POST', data, useRequestKey ? key : undefined)
    }
    if (isBudget && action.value==='create' && periodMonth.value) periodMonth.value=String(data.period_month).slice(0,7)
    const removed = ['delete','discard'].includes(action.value)
    const targetPage = removed && rows.value.length===1 ? Math.max(1,page.value-1) : page.value
    const success = removed ? '已删除' : withdrawing.value ? '草稿已撤销' : ['void','void_draft'].includes(action.value) ? '已作废' : '已保存'
    const createdShift = isShift && action.value==='create'
    close(); message.success(createdShift ? '已保存排班草稿，可在列表中复用到其他日期。' : success)
    if (isReimbursement) void refreshApprovalCount()
    await load(isProjectIncome || removed ? targetPage : 1)
    if (isPosition && Number.isSafeInteger(data.department_id)) positionGroups.value?.expand(data.department_id)
  } catch (reason) {
    const hint = action.value==='delete' ? '删除未完成。请核对关联记录和业务引用，已使用的档案可按需停用。'
      : withdrawing.value ? '撤销未完成。请刷新后核对单据状态，仅未被采用的最新草稿可以撤销。'
      : action.value==='discard' ? '删除未完成。请刷新后核对报销状态，仅从未提交的草稿可以删除。'
      : action.value==='end' && isMember ? '请核对成员有效期，先处理生效日及以后的排班和实播。'
      : isEmployee && data.employee_no ? '请核对新工号是否已被占用、格式是否正确，并检查其他填写项。'
      : action.value==='create' && isRoom ? '直播间未保存。请核对名称，并选择 1 至 20 中尚未登记的编号。' : undefined
    formError.value=isShift && reason instanceof ApiError && reason.status===409 && ['create','edit'].includes(action.value)
      ? '人员或直播间在该时段已有排班，请调整时间或重新选人。' : errorMessage(reason,hint)
    if (isReimbursement && reason instanceof ApiError && [403,409].includes(reason.status)) {
      void refreshApprovalCount()
      void load(1)
    }
    if (allocationPreview.value && reason instanceof ApiError && [400,403,409].includes(reason.status)) allocationPreview.value.refresh()
  } finally { saving.value=false }
}
const closingProject = ref<{version:number; month:string}>()
const costProject = ref<{version:number; month:string}>()
const sourceParent = ref<number>()
// 原单使用工作台声明的只读路径；应收保持报表的截止日。
const financeOriginals = new Map(businessResources.filter(r=>[
  'finance.income.menu.list','finance.receivable.menu.list','finance.receipt.menu.list','finance.invoice.menu.list',
].includes(r.menu)).map(r=>[r.menu.replace('.menu.list',''),r]))
const financeSource = ref<{resource:Resource; asOf:string; projectId:number; month:string; buttonKey:string}>()
function originalResource(row:Row) {
  if (!isProjectIncome || financeSource.value || !Number.isSafeInteger(row.source_id) || row.source_id < 1) return
  if (row.source_resource === 'finance.receivable' && !/^\d{4}-\d{2}-\d{2}$/.test(row.as_of ?? '')) return
  return financeOriginals.get(row.source_resource)
}
function dismissDetail() {
  ++detailGeneration
  detailOpen.value=false
  detail.value=undefined
  newerDetail.value=undefined
  detailUrl=''
}
async function loadDetail(url:string, quiet=false) {
  const token=++detailGeneration
  detailUrl=url
  if (!quiet) { detail.value=undefined; newerDetail.value=undefined }
  detailError.value='';detailOpen.value=true;detailBusy.value=!detail.value
  try {
    const result=await request<Row>(url)
    if (detailGeneration!==token) return
    if (!quiet || !detail.value) {
      detail.value=result
      newerDetail.value=undefined
    } else {
      detail.value=visibleSnapshot(detail.value,result)
      newerDetail.value=JSON.stringify(detail.value)===JSON.stringify(result) ? undefined : result
    }
  } catch (reason) {
    if (detailGeneration===token) {
      if (!temporaryFailure(reason)) {detail.value=undefined; newerDetail.value=undefined}
      detailError.value=errorMessage(reason)
    }
  }
  finally { if (detailGeneration===token) detailBusy.value=false }
}
async function showDetail(row:Row, sourceLine?:number, month=isProjectIncome ? incomeMonthOf(row) : periodMonth.value) {
  financeSource.value=undefined
  if (isProjectIncome) detailIncomeMonth.value=month
  sourceParent.value = sourceLine === undefined ? undefined : row.id
  const params = new URLSearchParams()
  if ((isReceivable || isProjectIncome) && asOf.value) params.set('as_of', asOf.value)
  if ((isProjectIncome || props.resource.menu === 'finance.reconciliation.menu.list') && month) params.set('period_month',month)
  const suffix = sourceLine === undefined ? '' : 'sources/' + sourceLine + '/'
  await loadDetail(props.resource.api + row.id + '/' + suffix + (params.size ? '?' + params : ''))
}
async function openFinanceOriginal(row:Row) {
  const resource = originalResource(row)
  if (!resource || !Number.isSafeInteger(detail.value?.id)) return
  const date = row.source_resource === 'finance.receivable' ? row.as_of : ''
  financeSource.value = {resource,asOf:date,projectId:detail.value!.id,month:detailIncomeMonth.value,
    buttonKey:row.source_resource+':'+row.source_id}
  await loadDetail(resource.api + row.source_id + '/' + (date ? '?' + new URLSearchParams({as_of:date}) : ''))
}
async function returnToProjectIncome() {
  const origin = financeSource.value
  if (!origin) return
  await showDetail({id:origin.projectId},undefined,origin.month)
  await nextTick()
  document.querySelector<HTMLButtonElement>('button[data-finance-original="'+origin.buttonKey+'"]')?.focus()
}
function tableColumns(entries:Row[]) {
  const keys = new Set(entries.flatMap(e=>Object.keys(e)))
  if (isProjectIncome && !financeSource.value) {
    keys.delete('source_resource')
    keys.delete('as_of')
    keys.delete('can_allocate')
    if (entries.some(originalResource)) keys.add('open_finance_original')
  }
  return [...keys].map(k=>({ key:k,dataIndex:k,title:detailLabel(k) }))
}
const internalFields = new Set(['actions','action_fields','action_version','revise_bearers','sections','source_title','source_resource','can_allocate','adopted_wages','adopted_performance_adjustments','can_revise_violation','workspace_labor','pending_labor'])
const detailLabel = (key:string) => {
  if (key==='open_finance_original') return '操作'
  if (financeSource.value) return labels[key] ?? key
  const source = detail.value?.source_resource
  if (source === 'finance.manual_expense' && expenseLabels[key]) return expenseLabels[key]
  const sourceLabels = source ? (catalog[source+'.menu.list'] ?? catalog[source+'.menu.manage'])?.detail?.labels : undefined
  return sourceLabels?.[key] ?? actions.detail?.labels?.[key] ?? fieldLabel(key)
}
function detailValue(key:string,value:unknown) {
  if (key==='overdue_days' && detail.value?.aging_bucket==='SETTLED' && value===0) return '已结清'
  if(value && typeof value==='object') return JSON.stringify(value,null,2)
  if (financeSource.value) return display(key,value)
  return displayedValue(key,value)
}
const detailKeys = computed(()=>Object.keys(detail.value ?? {}).filter(k=>k!=='reading_mode' && !internalFields.has(k) && (detail.value![k]===null || typeof detail.value![k]!=='object')))
// 旧表导入时可能同时保存同名岗位和职务。仅合并已获准查看的同名值，保留原始档案。
const rosterDetailKeys = computed(() => detailKeys.value.filter(k=>k!=='job_title' ||
  !detailKeys.value.includes('position_name') || !detail.value?.job_title || detail.value.job_title==='***' ||
  detail.value.job_title!==detail.value.position_name))
const detailItems = computed(() => {
  const record = detail.value
  if (!record) return []
  const keys = new Set(detailKeys.value)
  // 姓名和编号独立授权，任一可见就显示一行。审批快照另按该次原单的字段显示。
  if (isReimbursement) {
    if (keys.delete('applicant_name_snapshot')) keys.add('applicant_id')
    if (keys.delete('department_name_snapshot')) keys.add('department_id')
  }
  if (isManualExpense) {
    for (const party of ['project','department']) {
      keys.delete(party+'_name')
      if (record[party+'_name'] || record[party+'_id'] != null) keys.add(party+'_id')
      else keys.delete(party+'_id')
    }
  }
  if(isAttribution) for(const field of ['id','participant_id','session_metric_id','source_reference','revision_no','supersedes_id']) keys.delete(field)
  return [...keys].map(key => {
    if (isManualExpense && (key === 'department_id' || key === 'project_id')) {
      const nameKey = key === 'department_id' ? 'department_name' : 'project_name'
      return { key, label: fieldLabel(nameKey), value: namedParty(record, key, record[nameKey]) }
    }
    if (isReimbursement && (key === 'department_id' || key === 'applicant_id')) {
      const label = key === 'department_id' ? '登记时的部门' : '登记时的报销人'
      return { key, label, value: reimbursementParty(record, key) }
    }
    return { key, label: detailLabel(key), value: identityValue(record,key) ?? detailValue(key, record[key]) }
  })
})
const detailTables = computed(()=> {
  const record=detail.value ?? {}
  const sections=Object.entries(record).filter(([key,val])=>key!=='rent_rooms'&&!internalFields.has(key)&&Array.isArray(val)).map(([key,rows])=>({key,title:detailLabel(key),rows:rows as Row[]}))
  return [...sections,...(Array.isArray(record.sections) ? record.sections : [])] as {key?:string;title:string;rows:Row[]}[]
})
const expenseHighlights = ['category_code', 'subcategory_code', 'amount', 'remark']
function otherLineFields(line:Row) {
  return Object.keys(line).filter(key => !expenseHighlights.includes(key))
}
function refreshOnFocus() {
  if (loading.value || refreshing.value) return
  if (detailOpen.value && detailUrl) void loadDetail(detailUrl,true)
  void progress.value?.recheck()
  void load(page.value,true)
}
function refreshList() {
  if (isReimbursement) void refreshApprovalCount()
  refreshOnFocus()
}
function turnPage(next: number, size: number) {
  if (size !== pageSize.value) { pageSize.value = size; next = 1 }
  void load(next)
}
const emptyText = computed(() => {
  if (error.value || loading.value) return '—'
  if (pendingOnly.value) return '当前没有待我审批的报销单'
  const filtered = [rosterFilter, payrollFilter, attendanceFilter, metricFilter, shiftFilter, adjustmentFilter, incomeFilter]
    .some(filter => Object.values(filter.value).some(Boolean))
  return filtered || periodMonth.value || asOf.value || voucherNumber.value
    ? '没有符合当前查询条件的记录。' : `暂无${props.resource.name}记录。`
})
watch(pendingOnly, () => {
  if (route.path !== props.resource.path) return
  ++detailGeneration
  detailOpen.value = false
  detail.value = undefined
  close()
  void load(1)
})
// 两张单可能同时交出、交入。即使数量相同，也按本次授权重新读取当前页，保留正在填写的意见。
watch(approvalSummary, summary => {
  if (!pendingOnly.value || !summary) return
  if (!summary.count) {
    listQuery.cancel()
    refreshing.value = false
    ++generation
    rows.value = []; total.value = 0; page.value = 1; loading.value = false; error.value = ''
  } else if (!loading.value) {
    const lastPage = Math.ceil(summary.count / pageSize.value)
    void load(Math.min(page.value, lastPage), true)
  }
})
function resetIncomePage() {
  // 查询条件改变后撤下上一次的原单与待选应收，忽略迟到的详情响应。
  page.value = 1
  pickingProject.value = undefined
  ++detailGeneration
  detailOpen.value = false; detail.value = undefined; financeSource.value = undefined
}
function searchIncome(clear = false) {
  resetIncomePage()
  if (clear) incomeDraft.value = {...emptyIncomeFilter}
  incomeDraft.value.projectName = incomeDraft.value.projectName.trim()
  incomeFilter.value = {...incomeDraft.value}
  void load(1)
}
function resetIncomeQuery() {
  periodMonth.value = ''; endMonth.value = ''; asOf.value = ''
  searchIncome(true)
}
function changeFilter(event: Event, kind: 'period' | 'end' | 'asOf') {
  const value = (event.target as HTMLInputElement).value
  if (isProjectIncome) {
    resetIncomePage()
    if (kind === 'period') {
      // 部门候选取自业务月的项目归属，切月后重新取得服务端允许查询的部门。
      incomeOptions.value = undefined
      incomeDraft.value.department = ''; incomeFilter.value.department = ''
    }
  }
  if (kind === 'period') periodMonth.value = value
  else if (kind === 'end') endMonth.value = value
  else asOf.value = value
  void load(1)
}
async function loadLanding() {
  const from = route.query
  if(monthWorkspaceSource.value)periodMonth.value=String(from.period_month)
  if(fromPayrollWorkspace.value && isAttendance)attendanceFilter.value={period_month:scopeMonth.value,
    ...(from.pay_state==='pending_confirmation'?{work_state:'pending_confirmation'}:{})}
  if (isProjectIncome) {
    periodMonth.value = reportQueryValue(from, 'start_month') || reportQueryValue(from, 'period_month')
    const end = reportQueryValue(from, 'end_month')
    endMonth.value = end === periodMonth.value ? '' : end
    asOf.value = reportQueryValue(from, 'as_of')
    const filter = {...emptyIncomeFilter, projectName:reportQueryValue(from, 'project_name'), department:reportQueryValue(from, 'department_id')}
    for (const key of statusKeys) filter[key] = reportQueryValue(from, key)
    incomeDraft.value = {...filter}; incomeFilter.value = filter
    const number = Number(reportQueryValue(from, 'page')), size = Number(reportQueryValue(from, 'page_size'))
    if (Number.isSafeInteger(number) && number > 0) page.value = number
    if ([10,20,50,100].includes(size)) pageSize.value = size
  }
  // 从回款看板打开应收原单时沿用当时的截至日。
  if (isReceivable && typeof from.as_of==='string' && /^\d{4}-\d{2}-\d{2}$/.test(from.as_of)) asOf.value=from.as_of
  await load()
  // 待办只带单号。接收页重新读取原单；实际上下播时间留给经办人核对后填写。
  const workId = Number(isMonthMetric ? from.view_metric : isShift ? from.view_shift : from.fill_shift)
  if (route.path===props.resource.path && Number.isSafeInteger(workId) && workId>0) {
    if (isMonthMetric || isShift) await showDetail({id:workId})
    else if (props.resource.menu==='pm.live_session.menu.manage' && canCreate.value) {
      try {
        const shift=await request<Row>('/api/pm/shifts/'+workId+'/')
        if (shift.id===workId && shift.status_code==='PUBLISHED' && typeof shift.project_room_id==='number'
            && typeof shift.business_date==='string' && route.path===props.resource.path &&
            ['planned_shift_id','project_room_id','business_date'].every(field=>allowed.value.includes(field))) {
          await open('create')
          Object.assign(form.value,{planned_shift_id:workId,project_room_id:shift.project_room_id,business_date:shift.business_date})
        } else error.value='该班次已变化，请核对排班原单。'
      } catch(reason){error.value=errorMessage(reason)}
    }
  }
  // 班次日报可按原班次进入，原单接口仍按当前账号核对排班及经营读权。
  if(props.resource.menu==='pm.shift.menu.manage' && typeof from.operating_shift==='string' &&
      /^[1-9]\d*$/.test(from.operating_shift) && Number.isSafeInteger(Number(from.operating_shift))){
    operatingShift.value=Number(from.operating_shift)
  }
  if (['finance.invoice.menu.list','finance.receipt.menu.list','finance.receivable.menu.list'].includes(props.resource.menu)
      && route.path===props.resource.path && typeof from.view_original==='string' && /^[1-9]\d*$/.test(from.view_original)) {
    const id=Number(from.view_original)
    if(Number.isSafeInteger(id)) await showDetail({id})
  }
  if (props.resource.menu==='finance.income.menu.list' && route.path===props.resource.path &&
      typeof from.view_settlement==='string' && /^[1-9]\d*$/.test(from.view_settlement)) {
    const id = Number(from.view_settlement)
    if (Number.isSafeInteger(id)) await showDetail({id})
  }
  if ((isReimbursement || isManualExpense) && route.path===props.resource.path && typeof from.view_expense==='string'
      && /^[1-9]\d*$/.test(from.view_expense)) {
    const id = Number(from.view_expense)
    if (Number.isSafeInteger(id)) await showDetail({id})
  }
  if (props.resource.menu==='pm.month_result.menu.manage' && route.path===props.resource.path &&
      typeof from.view_month_result==='string' && /^[1-9]\d*$/.test(from.view_month_result)) {
    const id = Number(from.view_month_result)
    if (Number.isSafeInteger(id) && (!monthWorkspaceSource.value || (!error.value && rows.value.some(row=>row.id===id)))) await showDetail({id})
  }
  if (isPayroll && route.path === props.resource.path && typeof from.view_payroll==='string' && /^[1-9]\d*$/.test(from.view_payroll)) {
    const id = Number(from.view_payroll)
    if (Number.isSafeInteger(id)) await showDetail({id})
  }
  if (isProject && typeof from.view_project==='string' && route.path===props.resource.path) {
    const id = Number(from.view_project)
    if (Number.isSafeInteger(id) && id>0) openProject(id,'overview')
  }
  if (props.resource.menu==='pm.shift.menu.manage' && from.from_project && route.path===props.resource.path) {
    const project=Number(from.from_project)
    await router.replace({path:route.path})
    if(canCreate.value && Number.isSafeInteger(project) && project>0){shiftProject.value=project;void open('create')}
    return
  }
  if (!isInvoice || !from.settlement_feedback_id || route.path !== props.resource.path) return
  const sourceId = Number(from.settlement_feedback_id), projectId = Number(from.project_id)
  // 路由只传来源编号与筛选条件，自动选中后仍由结算候选和写入接口分别校验。
  await router.replace({path:route.path})
  if (!canCreate.value || !allowed.value.includes('settlement_feedback_id') || !Number.isSafeInteger(sourceId)
      || sourceId < 1 || !Number.isSafeInteger(projectId) || projectId < 1 || typeof from.period_month !== 'string'
      || !/^\d{4}-(0[1-9]|1[0-2])$/.test(from.period_month)) {
    error.value = '无法从该结算单登记开票，请重新核对结算版本和办理权限。'; return
  }
  void open('create')
  Object.assign(form.value,{project_id:projectId,business_period_month:from.period_month,settlement_feedback_id:sourceId})
}
watch(budgetProject, () => { if (isBudget && route.path === props.resource.path) void load(1) })
onMounted(()=>{
  // 同样的浏览器宽度下，侧栏收起/展开会改变台账可用空间。
  panelObserver=new ResizeObserver(([entry])=>{compact.value=entry.contentRect.width<=720})
  if(panel.value) panelObserver.observe(panel.value)
  void loadLanding()
})
onVisibleRefresh(refreshOnFocus)
onUnmounted(()=>{ panelObserver?.disconnect(); ++generation; ++formGeneration; ++detailGeneration })
</script>
<template>
  <p v-if="fromPayrollWorkspace" class="pay-context"><router-link :to="payrollReturn">返回部门月度核薪</router-link>
    <span>工资月 {{scopeMonth}} · {{scopeDepartment?'部门 #'+scopeDepartment:'全部授权部门'}}</span></p>
  <router-link v-if="monthWorkspaceSource" :to="monthWorkspaceReturn">返回项目月结工作台 · {{route.query.period_month}}</router-link>
  <router-link v-if="route.query.from_overview==='1' && ['/finance/income','/finance/invoices','/finance/receipts'].includes(route.path)" :to="financeReportLink(route,'/finance')">返回财务款项概览</router-link>
  <ProfitRanking v-if="resource.menu==='pm.month_result.menu.manage' && !monthWorkspaceSource && !route.query.view_month_result" @original="id=>showDetail({id})"/>
  <div class="page-heading"><h1>{{ resource.name }}</h1>
    <a-space wrap>
      <template v-if="sessionLedger">
        <router-link v-if="session.menus.some(m=>m.code==='pm.self_gsv.menu.manage')" to="/pm/self-gsv">场次登记</router-link>
        <router-link v-if="resource.path!=='/pm/live-sessions' && session.menus.some(m=>m.code==='pm.live_session.menu.manage')" to="/pm/live-sessions">实播场次</router-link>
        <router-link v-if="resource.path!=='/pm/participants' && session.menus.some(m=>m.code==='pm.participant.menu.manage')" to="/pm/participants">实播参与段</router-link>
      </template>
      <router-link v-if="!monthWorkspaceSource && ['/pm/month-results','/pm/close-reviews'].includes(resource.path)"
        :to="{path:'/pm',query:{period_month:periodMonth || undefined}}">项目月结工作台</router-link>
      <router-link v-if="!fromPayrollWorkspace && ['/hr/attendance-months','/hr/payroll-runs','/hr/payroll','/hr/employee-costs'].includes(resource.path) && monthlyWorkspace('hr')"
        :to="{path:'/hr',query:{pay_month:(isAttendance ? attendanceFilter.period_month : isPayroll ? payrollFilter.period_month : periodMonth) || undefined}}">部门月度核薪</router-link>
      <ViolationEntry v-if="violationEntry && !error" @saved="id=>{load(1);showDetail({id})}" />
      <ViolationRules v-if="violationRules && !error" />
      <AttendanceFilePreview v-if="isAttendance && canPreviewAttendanceFile && !error"
        :can-lookup="attendanceFields.includes('employee_no') && attendanceFields.includes('period_month')"
        :scope-month="fromPayrollWorkspace ? scopeMonth : undefined" :department="fromPayrollWorkspace ? scopeDepartment : undefined"
        @ledger="(month,number)=>applyAttendanceFilter({period_month:month,employee_no:number})" />
      <FeishuAttendance v-if="isAttendance" ref="feishu" :can-sync="canSyncFeishu && !error" :initial-month="attendanceFilter.period_month" @saved="load(1)" />
      <RosterImport v-if="isEmployee && rosterImportAllowed" :employee-detail-open="detailOpen"
      @view-employee="id=>showDetail({id})" @saved="load(1)" />
      <RosterImport v-if="isEmployee && payrollImports.length" :kinds="payrollImports" @saved="load(1)" />
      <a-button v-if="isPayrollRun" disabled>晚到提成补发（暂未开放）</a-button>
      <CountShares v-if="resource.menu==='pm.labor_share.menu.manage' && !loading && !error && canCountShare" :choose-departments="chooseShareDepartments" @saved="load(1)" />
      <MultiRoleShares v-if="resource.menu==='pm.labor_share.menu.manage' && !loading && !error && canCountShare" :choose-departments="chooseShareDepartments" @saved="load(1)" />
      <ManagementShares v-if="resource.menu==='pm.labor_share.menu.manage' && canManageShare" @saved="load(1)" />
      <HostShares v-if="resource.menu==='pm.labor_share.menu.manage' && canCreate" @saved="load(1)" @legacy="open('create')" />
      <a-button v-else-if="canCreate && !pendingOnly" :type="isAttendance && canPreviewAttendanceFile ? 'default' : 'primary'" @click="open('create')">{{ resource.createLabel }}</a-button></a-space></div>
  <p v-if="refreshWarning" role="status">{{ refreshWarning }}</p>
  <a-alert v-if="error" :message="error" class="form-alert" type="error" show-icon role="alert">
    <template #action><a-button type="link" @click="refreshList">重新读取</a-button>
      <a-button v-if="isProjectIncome && (hasIncomeFilter || periodMonth || endMonth || asOf)" type="link" @click="resetIncomeQuery">重置台账查询</a-button>
    </template>
  </a-alert>
  <section ref="panel" class="panel table-panel ledger-panel" :class="{'compact-ledger':compact}"><div class="table-toolbar"><h2>{{ pendingOnly ? '待我审批' : pageLayout?.list ?? (isPosition ? '部门岗位' : isProjectIncome ? '项目（金额单位：元）' : '记录') }} <span v-if="!loading && !error" class="count-badge">{{ total }}</span></h2>
    <div class="ledger-filters">
      <a-button v-if="canChooseColumns" class="field-toggle" size="small" :aria-pressed="!allShown" @click="chooseAll=!allShown"><UiIcon class="desktop-only" name="columns" />{{allShown?'仅看关键字段':'显示全部字段'}}</a-button>
      <div class="ledger-scope">
      <router-link v-if="pendingOnly" :to="resource.path">全部报销</router-link>
      <template v-if="budgetProject"><span>项目 #{{ budgetProject }}</span><router-link :to="resource.path">查看全部项目</router-link></template>
      <AttendanceFilters v-if="isAttendance && attendanceFields.length" :fields="fromPayrollWorkspace ? attendanceFields.filter(f=>f!=='period_month') : attendanceFields" :applied="attendanceFilter" @apply="applyAttendanceFilter" />
      <label v-if="!monthWorkspaceSource && resource.supportsPeriodFilter && !isPayroll && !isAttendance && (!isBudget || budgetMonthFilter) && (!isManualExpense || expenseMonthFilter)">所属月份 <input type="month" :value="periodMonth" @change="changeFilter($event,'period')"></label>
      <label v-if="isManualExpense && canFindVoucher">凭据号 <input v-model="voucherNumber" type="search" maxlength="128" @change="load(1)" @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"></label>
      <label v-if="isProjectIncome && maxIncomeMonths > 0">结束月份
        <input type="month" :value="endMonth" :min="periodMonth || '1000-01'" max="9999-11"
          :title="'留空查询单月，区间最多 ' + maxIncomeMonths + ' 个月'" @change="changeFilter($event,'end')">
      </label>
      <label v-if="isProjectIncome">回款截至日期（留空取业务月末） <input type="date" :value="asOf" @change="changeFilter($event,'asOf')"></label>

      <label v-if="isReceivable">截至日期（留空取今天） <input type="date" :value="asOf" @change="changeFilter($event,'asOf')"></label>
      </div>
      <small v-if="updated" class="update-time">上次更新 {{ updated }}</small>
      <a-button class="refresh-list" :loading="loading || refreshing" @click="refreshList"><UiIcon v-if="!loading && !refreshing" class="desktop-only" name="refresh" />刷新</a-button>
    </div></div>
    <RosterFilters v-if="isEmployee" @apply="applyRosterFilter" />
    <PayrollFilters v-if="isPayroll && payrollFields.length" :fields="fromPayrollWorkspace ? payrollFields.filter(f=>!['period_month','end_month'].includes(f)) : payrollFields" @apply="applyPayrollFilter" />
    <form v-if="isManualAdjustment && adjustmentFields.length" class="ledger-filters adjustment-search"
      aria-label="绩效调整筛选" @submit.prevent="searchAdjustments()">
      <label v-if="adjustmentFields.includes('business_month')">绩效归属月 <input v-model="adjustmentDraft.business_month" type="month"></label>
      <label v-if="adjustmentFields.includes('period_month')">发放月 <input v-model="adjustmentDraft.period_month" type="month"></label>
      <label v-if="adjustmentFields.includes('employee_name')">员工姓名 <input v-model="adjustmentDraft.employee_name" type="search" maxlength="128"></label>
      <label v-if="adjustmentFields.includes('status_code')">审批状态 <select :value="adjustmentDraft.status_code || ''" @change="adjustmentDraft.status_code=($event.target as HTMLSelectElement).value">
        <option value="">全部</option><option value="DRAFT">待确认</option><option value="CONFIRMED">已确认</option><option value="VOID">已撤销</option>
      </select></label>
      <div class="adjustment-query-actions"><a-button class="query-action" html-type="submit" type="primary">查询</a-button>
        <a-button @click="searchAdjustments(true)">清除筛选</a-button></div>
    </form>
    <p v-if="isPayroll && payrollFilter.project_id && rows.some(row=>Object.hasOwn(row,'employee_month_gross') || Object.hasOwn(row,'employee_month_net'))" class="month-total-note">个人整月金额按可查看的工资单和币种合计。同一人同月有多笔工资单时，整月金额只计一次。</p>
    <form v-if="isProjectIncome && (incomeOptions?.project_name || incomeDepartments.length || Object.keys(incomeStatuses).length)" class="ledger-filters income-search"
      aria-label="项目收入筛选" @submit.prevent="searchIncome()">
      <label v-if="incomeOptions?.project_name">项目名称 <input v-model="incomeDraft.projectName" type="search" maxlength="128" placeholder="输入全部或部分名称"></label>
      <label v-if="incomeDepartments.length">所属部门 <select v-model="incomeDraft.department">
        <option value="">全部部门</option><option v-for="dept in incomeDepartments" :key="dept.value" :value="dept.value">{{ dept.label }}</option>
      </select></label>
      <template v-for="key in statusKeys" :key="key"><label v-if="incomeStatuses[key]">{{incomeStatusLabels[key]}} <select v-model="incomeDraft[key]">
        <option value="">全部</option><option v-for="(name,value) in incomeStatuses[key]" :key="value" :value="value">{{name}}</option>
      </select></label></template>
      <a-button class="query-action" html-type="submit">查询</a-button>
      <a-button :disabled="!hasIncomeFilter" @click="searchIncome(true)">清除筛选</a-button>
    </form>
    <ShiftQueryPanel v-if="isShift" :fields="shiftFields" :applied="shiftFilter" @apply="applyShiftFilter" />
    <MetricQueryPanel v-if="isMonthMetric" :fields="metricFields" :rows="rows" :loading="loading" :page-total="metricPageTotal"
      :totals="metricTotals" :report-count="total" @apply="applyMetricFilter" />
    <BoardProgress v-if="isMonthMetric && !loading && !error" ref="progress" kind="gsv" :filters="metricFilter"/>
    <PositionGroups v-if="isPosition" ref="positionGroups" :rows="rows" :names="departmentNames" :loading="loading" :failed="!!error">
      <template #actions="{row}"><LedgerRowActions :buttons="rowButtons(row)" :compact="compact" @select="cmd=>selectAction(cmd,row)" /></template>
    </PositionGroups>
    <div v-else-if="loading && !rows.length" class="ledger-loading" role="status">
      <span class="sr-only">正在读取{{ resource.name }}。</span>
      <div v-for="line in 8" :key="line" aria-hidden="true"><i></i><i></i><i></i></div>
    </div>
    <p v-else-if="isShift && !loading && !error && !rows.length && Object.keys(shiftFilter).length" class="shift-query-empty" role="status">没有符合条件的排班</p>
    <div v-else-if="isAttribution && compact && rows.length" class="attribution-cards">
      <article v-for="r in rows" :key="r.id"><strong v-if="Object.hasOwn(r,'participant_id')">{{personText(r) || '人员信息受限'}}</strong>
        <small v-if="r.object_context?.employee_name">姓名取现名</small>
        <p v-if="locationText(r)">{{locationText(r)}}</p><p v-if="Object.hasOwn(r,'session_metric_id')">{{intervalText(r)}}</p>
        <dl><template v-for="k in ['personal_gmv','personal_gsv','personal_ad_spend']" :key="k"><div v-if="Object.hasOwn(r,k)"><dt>{{fieldLabel(k)}}</dt><dd>{{formatDecimal(r[k])}}</dd></div></template></dl>
        <span>{{display('status_code',r.status_code)}}</span><LedgerRowActions :buttons="rowButtons(r)" :compact="compact" @select="cmd=>selectAction(cmd,r)" />
      </article>
    </div>
    <a-table v-else v-table-scroll="resource.name+'表格'" :columns="tableColumnsWithActions"
        :class="{'room-table':isRoom,'project-table':isProject,'identity-table':isAttribution,'phone-records':phoneView}" :table-layout="isRoom ? 'auto' : undefined"
      :data-source="rows" :pagination="false" :row-key="ledgerRowKey" :loading="loading"
      :locale="{emptyText}"
      :scroll="{x:isRoom || isAttribution ? '100%' : 'max-content'}">
      <template #bodyCell="{column,record}">
        <LedgerRowActions v-if="column.key==='operation'" :buttons="rowButtons(record)" :compact="compact" @select="cmd=>selectAction(cmd,record)" />
        <span v-else-if="isMember && column.key==='status_code'" class="ledger-cell"
          :data-tone="memberState(record)==='已结束' ? 'neutral' : cellTone(column.key,record.status_code)">{{memberState(record)}}</span>
        <AdoptedSource v-else-if="sourceTitle(resource.path,column.key)" :path="resource.path" :field="column.key" :row="record"/>
        <details v-else-if="amountSources(resource.path,column.key,record).length" class="amount-sources">
          <summary :aria-label="fieldLabel(column.key)+' '+displayedValue(column.key,record[column.key])+'，核对来源'">{{displayedValue(column.key,record[column.key])}}</summary>
          <AdoptedSource v-for="k in amountSources(resource.path,column.key,record)" :key="k" :path="resource.path" :field="k" :row="record"/>
        </details>
        <span v-else-if="isAttribution && column.key==='venue'">{{locationText(record) || '场次归属待核'}}</span>
        <router-link v-else-if="column.key==='settlement_feedback_id' && record.object_context?.settlement?.id && session.menus.some(m=>m.code==='finance.income.menu.list')"
          :to="{path:'/finance/income',query:{view_settlement:record.object_context.settlement.id}}">{{identityValue(record,column.key)}}</router-link>
        <span v-else-if="identityValue(record,column.key)!==undefined">{{identityValue(record,column.key)}}<small v-if="['participant_id','employee_id'].includes(column.key) && record.object_context?.employee_name" class="name-origin">现名</small></span>
        <div v-else-if="isProject && column.key==='name' && Number.isSafeInteger(record.id)" class="project-cell">
          <button type="button" class="project-name" @click="openProject(record.id,'overview')">{{ displayedValue('name',record.name) }}</button>
          <div><button type="button" @click="openProject(record.id,'people')">项目人员</button><button v-if="record.scheme_binding_link" type="button" @click="openProject(record.id,'plans')">绩效方案</button></div>
        </div>
        <HealthLight v-else-if="isProject && column.key==='health_code'" :value="record.health_code"
          :actionable="Number.isSafeInteger(record.id)" @open="healthProject=record" />
        <div v-else-if="isProjectIncome && column.key==='payment_status'" class="income-payment">
          <span v-if="Object.hasOwn(record,'payment_status')" class="payment-state">{{ display('payment_status',record.payment_status) }}</span>
          <dl><template v-if="Object.hasOwn(record,'received_amount')"><dt>已回款</dt><dd>{{ displayedValue('received_amount',record.received_amount) }}</dd></template>
            <template v-if="Object.hasOwn(record,'remaining_amount')"><dt>剩余应收</dt><dd>{{ displayedValue('remaining_amount',record.remaining_amount) }}</dd></template></dl>
          <a-button v-if="record.can_allocate===true" type="link" size="small" @click="pickingProject={id:record.id,month:incomeMonthOf(record)}">确认回款</a-button>
        </div>
        <span v-else-if="isEmployee && column.key==='full_name' && typeof record.full_name==='string' && /^[\u3400-\u9fffA-Za-z]/.test(record.full_name)"
          class="ledger-cell person-name" :data-initial="record.full_name.slice(0,1)">{{displayedValue(column.key,record.full_name)}}</span>
        <span v-else-if="isEmployee && column.key==='account_id' && record.account_login" class="ledger-cell">{{record.account_login}}</span>
        <span v-else-if="isEmployee && column.key==='department_id'" class="ledger-cell">{{rosterDepartment(record)}}</span>
        <span v-else-if="isDepartment && column.key==='parent_id'" class="ledger-cell">{{ record.parent_id === null ? '无上级' : (record.parent_name ?? (Number.isSafeInteger(record.parent_id) ? '#' + record.parent_id : display(column.key,record.parent_id))) }}</span>
        <span v-else-if="isDepartment && column.key==='hierarchy_level'" class="ledger-cell">{{ record.hierarchy_level ? '第 ' + record.hierarchy_level + ' 级' : '—' }}</span>
        <span v-else-if="isReimbursement && (column.key==='department_id' || column.key==='applicant_id')" class="ledger-cell">
          {{ reimbursementParty(record, column.key) }}
        </span>
        <span v-else-if="resource.menu==='pm.labor_share.menu.manage' && (column.key==='numerator' || column.key==='denominator')" class="ledger-cell">{{ laborWeight(record[column.key],record.method_code) }}</span>
        <span v-else-if="column.key==='overdue_days' && record.aging_bucket==='SETTLED' && record.overdue_days===0" class="ledger-cell">已结清</span>
        <span v-else class="ledger-cell" :data-tone="cellTone(column.key,record[column.key])">{{ (isRoiPlan || isMember) && column.key==='role_code' ? roiPlanRoles[record.role_code] ?? display(column.key,record[column.key]) : displayedValue(column.key,record[column.key]) }}</span>
      </template>
    </a-table><div v-if="!isPosition && total > 10" class="pagination"><a-pagination :simple="compact" :current="page" :total="total" :page-size="pageSize" :show-size-changer="!compact" :page-size-options="['10','20','50','100']" @change="turnPage" /></div>
  </section>
  <ProjectMonthClose v-if="closingProject" v-bind="closingProject" @close="closingProject=undefined"
    @saved="closingProject=undefined; refreshList()" />
  <ProjectCostEntry v-if="costProject" v-bind="costProject" @close="costProject=undefined" @saved="costProject=undefined; refreshList()" />
  <RosterAccountBinding v-if="isEmployee && accountBinding" v-bind="accountBinding" @close="accountBinding=undefined" @saved="bindingSaved" />
  <RosterWithdrawHire v-if="isEmployee && withdrawal" v-bind="withdrawal" @close="withdrawal=undefined" @saved="withdrawalSaved" />
  <IncomeAllocationPicker v-if="isProjectIncome && pickingProject" :project-id="pickingProject.id" :month="pickingProject.month"
    :as-of="asOf" @close="pickingProject=undefined" @select="openIncomeAllocation" />
  <a-modal :open="!!action" :title="title" :width="690" :mask-closable="false" :keyboard="!saving" :closable="!saving" :cancel-button-props="{disabled:saving}" :ok-text="openingProject ? (openingStep===1 ? '下一步' : '保存项目') : isRelease ? '确认发布' : withdrawing ? '确认撤销' : removalLabel[action] ?? '提交'" cancel-text="取消"
    :confirm-loading="saving" :ok-button-props="{ disabled:!!shiftTimeHint || !!newerFormRow || choiceBusy || prefillBusy || prefillFailed || awaitingPreview || (isDepartment && fields.includes('parent_id') && !departmentParentReady), danger:activeSpec?.danger }" @ok="submit" @cancel="close">
    <p v-if="newerFormRow" role="status">单据有更新，已保留你的输入。<a-popconfirm title="放弃当前输入并查看新版？" ok-text="查看新版" cancel-text="保留输入" @confirm="open(action,newerFormRow)"><a-button type="link">查看新版</a-button></a-popconfirm></p>
    <a-alert v-if="formError" :message="formError" class="form-alert" type="error" show-icon role="alert" />
    <div v-if="unavailableHireChoices.length" class="hire-errors" role="status">
      {{ unavailableHireChoices.map(fieldLabel).join('、') }}选项加载失败，请重试或检查查看权限。
      <button type="button" @click="loadChoices()">重新加载</button>
    </div>
    <div v-if="invalidHireFields.length" class="hire-errors" role="alert">
      <strong>请补全或修改以下 {{ invalidHireFields.length }} 项</strong>
      <button v-for="field in invalidHireFields" :key="field" type="button" @click="locateHireField(field)">{{fieldLabel(field)}}<span class="sr-only">{{hireErrors?.[field]}}</span></button>
    </div>
    <a-alert v-if="shiftTimeHint" :message="shiftTimeHint" class="form-alert" type="warning" show-icon role="alert" />
    <p v-if="current">当前记录 · {{ objectLabel(current) }}</p>
    <dl v-if="withdrawing && current && isSettlementIncome" class="record-fields" aria-label="待撤销结算">
      <template v-for="field in ['project_id','business_period_month','settlement_period_month','recognized_income_amount','settlement_amount','net_settlement_amount','revision_no']" :key="field">
        <template v-if="current[field]!=null"><dt>{{fieldLabel(field)}}</dt><dd>{{identityValue(current,field) ?? displayedValue(field,current[field])}}</dd></template>
      </template>
    </dl>
    <dl v-if="isManualExpense && current && (action==='confirm' || withdrawing)" class="record-fields" :aria-label="withdrawing ? '待撤销费用' : '待确认费用'">
      <template v-for="field in ['entity_name','voucher_line','period_month','expense_subject','project_detail','amount','bearer_code','project_name','department_name','source_reference','payment_reference_label','correction_reason']" :key="field">
        <template v-if="current[field] != null && current[field]!==''"><dt>{{fieldLabel(field)}}</dt><dd>{{displayedValue(field,current[field])}}</dd></template>
      </template>
    </dl>
    <RentRooms v-if="isManualExpense && action==='confirm' && Array.isArray(current?.rent_rooms)" :model-value="current?.rent_rooms" readonly />
    <p v-if="isDepartment && action==='create' && !fields.includes('parent_id')">保存后为第 1 级部门（无上级）。</p>
    <dl v-if="isAttendance && current && (action==='confirm' || action==='revise')" class="record-fields">
      <template v-for="field in ['employee_name','employee_no','period_month','unit_code','required_units','credited_units','source_reference']" :key="field">
        <template v-if="Object.hasOwn(current, field)">
          <dt>{{ fieldLabel(field) }}</dt>
          <dd>{{ field === 'credited_units' && current[field] == null ? '待补录' : displayedValue(field, current[field]) }}</dd>
        </template>
      </template>
    </dl>
    <p v-if="isBudget && (action==='create' || action==='revise')">GSV 和结款按项目当月有效自然日均分，尾差计入最后一天。ROI 按整月填写。</p>
    <dl v-if="isBudget && current && action==='confirm'" class="record-fields">
      <template v-for="field in ['target_gsv','target_settlement','target_roi']" :key="field">
        <dt>{{ budgetLabels[field] }}</dt><dd>{{ display(field,current[field]) }}</dd>
      </template>
    </dl>
    <p v-if="isInvoice && current && (action==='confirm' || action==='update') && comparableAmount(current.suggested_gross_amount) !== null">
      <template v-if="current.settlement_no">结算原单 {{ current.settlement_no }} · </template>建议开票金额 {{ formatDecimal(current.suggested_gross_amount) }} 元
      <template v-if="action==='confirm' && comparableAmount(current.gross_amount) !== null"> · 本次价税合计 {{ formatDecimal(current.gross_amount) }} 元</template>
    </p>
    <p v-if="isInvoice && current?.settlement_feedback_id && (action==='confirm' || action==='update') && current.revision_no===1">
      如果结算原单已更正，请作废这张草稿后从新结算版本登记。
    </p>
    <p v-if="activeSpec?.confirm">{{ activeSpec.confirm }}</p>
    <p v-if="isManualAdjustment && (action==='confirm' || withdrawing) && current">{{current.employee_name}} · {{display('business_month',current.business_month)}} · 原绩效 {{formatDecimal(current.original_amount)}} 元 · 本次增减 {{formatDecimal(current.amount)}} 元<br />{{current.reason}}</p>
    <p v-if="isWageEntry && (action==='create' || action==='revise')">奖励和扣罚都填写正数，系统按类型计入工资。同一员工的每笔奖扣使用独立原单行号。</p>
    <p v-if="isWageEntry && (action==='confirm' || withdrawing) && current">{{current.employee_name}} · {{display('period_month',current.period_month)}} · {{display('entry_kind',current.entry_kind)}} {{formatDecimal(current.entry_amount)}} 元<br />{{current.source_record_key}} · {{current.reason}}</p>
    <p v-if="isManualAdjustment && action==='create'">增加填正数，扣减填负数。保存后由另一名审批人确认。</p>
    <label v-if="action==='attach_original'" class="invoice-upload">发票原件 <input type="file" accept=".pdf,.png,.jpg,.jpeg" @change="original=($event.target as HTMLInputElement).files?.[0]"></label>
    <p v-if="action === 'create' && resource.menu === 'pm.reading.menu.manage'">GMV、广告消耗和 GSV 至少填写一项。</p>
    <a-form layout="vertical" @submit.prevent="submit">
      <AttributionSources v-if="isAttribution && (action==='create' || action==='revise') && fields.includes('session_metric_id')"
        :key="key" :original="action==='revise'?current:undefined" :disabled="saving || prefillBusy"
        v-model:participant="form.participant_id" v-model:metric="form.session_metric_id"/>
      <a-form-item v-if="isLiveInterval && action==='create'" label="读数方式">
        <a-radio-group v-model:value="cumulativeMode" :disabled="saving">
          <a-radio-button :value="false">直接填区间金额</a-radio-button><a-radio-button :value="true">用累计读数算差额</a-radio-button>
        </a-radio-group>
      </a-form-item>
      <CumulativeIntervalFields v-if="cumulativeMode" v-model="cumulative" :fields="fields" :disabled="saving || prefillBusy" :revision="action==='revise'" />
      <MetricScreenshot v-if="isLiveInterval && action==='create' && !cumulativeMode && Number(form.session_id)>0"
        :key="form.session_id" :path="'/api/pm/live-sessions/'+form.session_id+'/interval-screenshot/'" :existing="form" interval @adopt="applyIntervalScreenshot"/>
      <template v-if="openingProject">
        <h3>{{ openingStep===1 ? '1 / 2　项目建档' : '2 / 2　初始化本月目标' }}</h3>
        <p v-if="openingStep===2">{{ roomStaff.length ? '保存时将同步建立 '+roomStaff.length+' 条直播间人员关联。' : '本次只保存项目名单，排班前需关联直播间人员。' }} <a-button type="link" :disabled="saving" @click="openingStep=1; formError=''">返回建档信息</a-button></p>
      </template>
      <p v-if="registeringHire" class="hire-note">带 <strong>*</strong> 的项目必填，其他资料可后补。{{ employeeNumberHint }}</p>
      <p v-else-if="isEmployee && action==='rehire'" class="hire-note">再入职将生成新工号。{{ employeeNumberHint }}</p>
      <p v-else-if="currentEmployeeNo" class="hire-note">当前工号 <strong class="current-no">{{ currentEmployeeNo }}</strong>，留空沿用。<template v-if="action==='regularize'">新工号保存后立即生效。如需转正当天改号，请先留空，届时在「编辑档案」中填写。</template></p>
      <div class="form-grid" :class="{'opening-fields':openingProject || rosterForm}"><template v-for="field in visibleFields" :key="field">
        <h4 v-if="rosterForm && rosterHeadings[field]" class="opening-group">{{ rosterHeadings[field] }}<small v-if="registeringHire" class="hire-kind">{{ rosterHeadings[field]==='入职信息' ? '必填' : '选填' }}</small></h4>
        <p v-if="registeringHire && rosterHeadings[field]==='证件登记'" class="hire-tip">登记证件时，类型和号码需一起填写。居民身份证可自动识别出生日期和性别。</p>
        <p v-if="rosterForm && rosterHeadings[field]==='员工档案核验'" class="hire-tip">核验出生日期或性别时，请同时填写核验材料索引。可填档案编号或存放位置，更正时需重新填写。</p>
        <h4 v-if="openingProject && openingStep===1 && openingHeadings[field]" class="opening-group">{{ openingHeadings[field] }}</h4>
        <a-form-item v-if="openingProject && field===commissionField" label="佣金约定形式" html-for="opening-commission-kind"><a-select id="opening-commission-kind" v-model:value="commissionField" :options="commissionKinds.filter(k=>fields.includes(k)).map(k=>({value:k,label:labels[k]}))" /></a-form-item>
        <ScheduleReleaseFields v-if="isRelease && field==='date_from'" v-model:first="form.date_from" v-model:last="form.date_to"
          v-model:chosen="form.shift_revisions" :project="form.project_id ?? current?.project_id" :batch="current?.id" :disabled="saving || prefillBusy" />
        <ShiftLocation v-else-if="isShift && field==='project_room_id' && action==='create'" v-model="form.project_room_id"
          :initial-project="shiftProject" :business-date="form.business_date" :disabled="saving" @location="shiftLocationLabel=$event" />
        <ShiftHostField v-else-if="isShift && shiftPersonField(field) && action==='create'" v-model="form[field]" :field="field"
          :exclude-id="field==='second_host_id' ? form.host_id : undefined" :room-id="form.project_room_id"
          :location="shiftLocationLabel" :refresh-key="shiftCrewRevision" @bound="shiftCrewRevision++"
          :business-date="form.business_date" :start="form.planned_start_at" :end="form.planned_end_at" :disabled="saving" />
        <ManualPerformanceResult v-else-if="isManualAdjustment && action==='create' && field==='result_id'"
          v-model="form.result_id" :initial-month="adjustmentFilter.business_month" :disabled="saving" />
        <div v-else-if="isPayrollRun && field==='performance_merge_basis'">
          <LedgerField v-if="(form.performance_ids ?? current?.performance_ids?.match(/\d+/g) ?? []).length>1 || form.performance_merge_basis"
            v-model="form.performance_merge_basis" field="performance_merge_basis" input-id="business-performance_merge_basis"
            label="绩效合并依据" :required="(form.performance_ids ?? current?.performance_ids?.match(/\d+/g) ?? []).length>1" :disabled="saving" />
        </div>
        <PayrollSourceChoices v-else-if="isPayrollRun && (field==='performance_ids' || field==='adjustment_ids')"
          v-model="form[field]" :kind="field==='performance_ids'?'performance':'adjustment'"
          :assignment="form.assignment_id ?? current?.assignment_id" :month="form.period_month ?? current?.period_month"
          :record-id="action==='revise' ? current?.id : undefined"
          :initial="action==='revise' ? current?.[field] : undefined" :disabled="saving" />
        <AttendanceAssignment v-else-if="(isAttendance || isWageEntry || isPayrollRun) && field==='assignment_id' && action==='create'"
          v-model="form.assignment_id" :month="form.period_month" :department="fromPayrollWorkspace ? scopeDepartment : undefined" :kind="isPayrollRun ? 'payroll' : isWageEntry ? 'wage' : 'attendance'" :disabled="saving" />
        <DepartmentParent v-else-if="isDepartment && field==='parent_id'" v-model="form.parent_id"
          :editing-id="current?.id" :initial-parent="current?.parent_id" :disabled="saving || prefillBusy" @ready="departmentParentReady=$event" />
        <HireManager v-else-if="registeringHire && field==='manager_employee_id'" v-model="form.manager_employee_id" :disabled="saving" />
        <ReimbursementApplicant v-else-if="isReimbursement && field==='applicant_id' && action==='create'"
          v-model="form.applicant_id" :date="form.reimbursement_date" :department="form.department_id" :disabled="saving || choiceBusy" />
        <ReimbursementPayableLine v-else-if="isReimbursement && action==='pay_line' && field==='approved_line_no' && current"
          :key="current.id" :record-id="current.id" v-model="form.approved_line_no" :amount="form.paid_amount"
          :disabled="saving" @ready="payableLineReady=$event" @version="current.action_version=$event" @change-line="delete form.paid_amount" />
        <InvoiceSettlement v-else-if="isInvoice && field==='settlement_feedback_id' && action==='create'" :project-id="form.project_id"
          :month="form.business_period_month" :model-value="form.settlement_feedback_id" :disabled="saving || choiceBusy"
          @select="selectInvoiceSource" />
        <RoiPlanScope v-else-if="isRoiPlan && field==='project_room_id' && action" v-model:room-id="form.project_room_id" v-model:role="form.role_code"
          :valid-from="form.valid_from" :valid-to="form.valid_to" :disabled="saving" />
        <RentRooms v-else-if="isManualExpense && field==='rent_rooms'" v-model="form.rent_rooms" :total="String(form.amount ?? '')"
          :projects="choices[relations.project_id] ?? []" :disabled="saving || prefillBusy || choiceBusy" />
        <ManualPaymentMatch v-else-if="isManualExpense && current && field==='reimbursement_payment_id'" :record-id="current.id"
          :version="current.action_version" :current-id="current.reimbursement_payment_id" :current-label="current.payment_reference_label"
          :disabled="saving" @update:model-value="form[field]=$event" />
        <template v-else-if="isInvoice && field==='initial_adjustment_reason'">
          <a-form-item v-if="adjustsInvoice || (action==='update' && current?.settlement_feedback_id)"
            label="首次调额理由" html-for="business-initial_adjustment_reason" :required="adjustsInvoice"
            :validate-status="formError===missingReason && !form[field]?.trim() ? 'error' : undefined">
            <a-textarea id="business-initial_adjustment_reason" v-model:value="form[field]" :maxlength="255"
              :disabled="saving || prefillBusy" :aria-required="adjustsInvoice" aria-describedby="invoice-adjustment-help" />
            <span id="invoice-adjustment-help">说明本次票面金额与结算原单全额不同的原因。</span>
          </a-form-item>
        </template>
        <LedgerField v-else-if="!(isAttribution && ['participant_id','session_metric_id'].includes(field)) && !(cumulativeMode && (field==='gmv' || field==='ad_spend')) && field!=='lines' && !(isRoiPlan && field==='role_code')"
          :model-value="form[field]" @update:model-value="updateField(field,$event)" :input-id="'business-'+field" :field="field"
          :label="activeSpec?.labels?.[field] ?? fieldLabel(field)" :field-options="fieldOptions(field)" :choices="fieldChoices(field)"
          :disabled="choiceBusy || prefillBusy || saving || (fromPayrollWorkspace && field==='period_month')"
          :required="!optional.includes(field) || (isManualExpense && (field==='department_id' || (field==='project_id' && !expenseTargets.includes('COMPANY'))))"
          :conditional-required="hireCheck?.required.has(field)" :error-text="hireErrors?.[field]"
          :placeholder="registeringHire ? (field==='position_id' && !form.department_id ? '请先选择部门' : hirePlaceholders[field])
            : currentEmployeeNo && field==='employee_no' ? '选填，留空沿用当前工号' : undefined" />
        <OpeningRoomStaff v-if="field==='host_ids' && canStaff && form.room_ids?.length" :key="form.department_id"
          v-model="roomStaff" :room-ids="form.room_ids" :host-ids="openingHosts" :rooms="fieldChoices('room_ids') ?? []"
          :employees="fieldChoices('host_ids') ?? []" :disabled="choiceBusy || saving" />
        <small v-if="isManualExpense && field==='source_reference' && form.bearer_code==='COMPANY'">未选项目，此笔归入公司直接支出。请注明支出原因。</small>
        <InvoiceProjectBasis v-if="isInvoice && action==='create' && field==='business_period_month' && invoiceBasisAllowed && form.project_id && form.business_period_month"
          :project-id="form.project_id" :month="form.business_period_month" />
      </template></div>
      <AllocationPreview v-if="allocating && current" ref="allocationPreview" :receivable-id="current.id"
        :receipt-id="form.receipt_id" :effective-on="form.effective_on" :amount="form.amount" />
      <template v-if="fields.includes('lines')">
        <p v-if="prefillBusy || choiceBusy" role="status">正在读取费用明细…</p>
        <div v-else-if="!prefillFailed" :inert="saving">
          <ReimbursementLines v-model="form.lines" :projects="choices[relations.project_id]" :allowed="writable" />
          <ReimbursementTotal v-if="writable.includes('line_amount')" :summary="expenseTotal" />
        </div>
      </template>
    </a-form>
  </a-modal>
  <ShiftOperatingDay v-if="operatingShift" :shift-id="operatingShift" @close="operatingShift=undefined" />
  <ShiftReplacement v-if="shiftReplacement" v-bind="shiftReplacement" @close="shiftReplacement=undefined" @saved="shiftReplacement=undefined;refreshList()" />
  <ShiftStaffingReview v-if="staffingShift" v-bind="staffingShift" @close="staffingShift=undefined" @saved="staffingShift=undefined;refreshList()" />
  <ShiftRepeat v-if="repeatShift" v-bind="repeatShift" @close="repeatShift=undefined" @saved="repeatShift=undefined;refreshList()" />
  <ShiftReviewDialog v-if="shiftReview" :key="shiftReview.pending+'-'+shiftReview.decision" v-bind="shiftReview"
    @close="shiftReview=undefined" @refresh="refreshList" />
  <a-drawer v-if="funnelSession" open :title="'场次 #'+funnelSession+' · 高阶指标'" :width="'min(820px,100vw)'"
    :keyboard="!funnelDialogOpen" :closable="!funnelDialogOpen" :mask-closable="!funnelDialogOpen" @close="funnelSession=undefined">
    <FunnelSourcesPanel :key="funnelSession" :fixed-session="funnelSession" today="" :rooms="[]" @dialog="value=>funnelDialogOpen=value"
      :sessions="[{id:funnelSession,label:'场次 #'+funnelSession}]"
      :source-path="'/api/pm/live-sessions/'+funnelSession+'/funnel-sources/'"
      :definition-path="'/api/pm/live-sessions/'+funnelSession+'/funnel-definitions/'" />
  </a-drawer>
  <CommissionReviewMembers v-if="commissionContext" :key="route.fullPath" v-bind="commissionContext" @close="closeCommissionContext" />
  <a-modal v-else-if="hasCommissionQuery" open title="核算入口无效" :footer="null" @cancel="closeCommissionContext">
    <p>请返回绩效方案库，重新选择项目、角色和月份。</p>
    <a-button @click="closeCommissionContext">关闭</a-button>
  </a-modal>
  <ProjectTeam v-else-if="isProject && teamProject" :project-id="teamProject" :initial-tab="projectTab" @changed="refreshList" @close="teamProject=undefined" />
  <a-drawer v-if="healthProject" open title="项目健康灯" width="min(540px,100vw)" @close="healthProject=undefined">
    <h2 class="health-project">{{ objectLabel(healthProject) }}</h2>
    <ProjectHealth :key="healthProject.id" :project-id="healthProject.id" standalone @current="syncHealth" />
  </a-drawer>
  <a-drawer :open="detailOpen" :title="detail?.source_title ?? ((financeSource?.resource.name ?? resource.name)+'详情')" :width="'min(720px, 100vw)'" @close="dismissDetail">
    <p v-if="newerDetail" role="status">单据有更新 <a-button type="link" @click="detail=newerDetail; newerDetail=undefined">查看新版</a-button></p>
    <a-button v-if="sourceParent" type="link" @click="showDetail({id:sourceParent})">返回月结版本</a-button>
    <a-button v-if="financeSource" type="link" @click="returnToProjectIncome">返回项目月收入依据</a-button>
    <p v-if="financeSource?.asOf">截至 {{ financeSource.asOf }}</p>
    <p v-if="isReceivable">截至{{ asOf || '今天' }}</p>
    <a-alert v-if="detailError" :message="detailError" type="error" show-icon /><a-spin :spinning="detailBusy"><template v-if="detail">
      <section v-if="isAttribution"><strong v-if="Object.hasOwn(detail,'participant_id')">{{personText(detail,true) || '人员信息受限'}}</strong><p>{{locationText(detail,true)}} {{intervalText(detail)}}</p>
        <details><summary>来源与版本</summary><dl class="record-fields"><template v-for="k in ['id','participant_id','session_metric_id','source_reference','revision_no','supersedes_id']" :key="k"><template v-if="Object.hasOwn(detail,k)"><dt>{{fieldLabel(k)}}</dt><dd>{{display(k,detail[k])}}</dd></template></template></dl></details>
      </section>
      <DutyShortcut v-if="isShift && detailOpen && Number.isSafeInteger(detail.id)" :shift-id="detail.id" :business-date="detail.business_date" />
      <router-link v-if="detail.bank_origin && session.menus.some(m=>m.code==='finance.bank_entry.menu.list')"
        :to="{path:'/finance/bank-entries',query:{entry:detail.bank_origin.id}}">查看银行原流水 · {{detail.bank_origin.bank_reference}}</router-link>
      <section v-if="detail.cash_invoice" aria-label="按结算单对票款">
        <h3>按结算单对票款</h3>
        <p>截至月末待匹配到结算的净到账 {{detail.cash_invoice.unmatched_cash}} 元，独立发票净额 {{detail.cash_invoice.independent_invoiced}} 元，未关联结算的应收余额 {{detail.cash_invoice.unlinked_balance}} 元。本月实际退款 {{detail.cash_invoice.month_refunds}} 元。</p>
        <p v-if="detail.cash_invoice.cash_to_review && detail.cash_invoice.cash_to_review!=='0.00'">需核对到账更正或退款冲回 {{detail.cash_invoice.cash_to_review}} 元。</p>
        <div style="overflow:auto"><table class="ant-table"><thead><tr><th>结算单 / 业务月</th><th>已匹配到账</th><th>本月净开票</th><th>累计净开票</th><th>已收待开</th><th>应收余额</th><th>原单编号</th></tr></thead>
          <tbody><tr v-for="(s,i) in detail.cash_invoice.rows" :key="i"><td>{{s.settlement_no}} · {{s.business_month}}</td>
            <td>{{s.matched_cash}}</td><td>{{s.month_invoiced}}</td><td>{{s.net_invoiced}}</td><td>{{s.received_unbilled??'待核对退款'}}</td><td>{{s.closing_balance}}</td>
            <td><div v-if="s.receipt_ids.length">到账 #{{s.receipt_ids.join('、')}}</div><div v-if="s.invoice_ids.length">发票 #{{s.invoice_ids.join('、')}}</div><div v-if="s.receivable_ids.length">应收 #{{s.receivable_ids.join('、')}}</div></td></tr></tbody>
        </table></div>
      </section>
      <template v-if="isEmployee">
        <section v-for="group in rosterDetailGroups.filter(g=>g.fields.some(field=>rosterDetailKeys.includes(field)))" :key="group.name">
          <h3>{{ group.name }}</h3>
          <dl class="record-fields"><template v-for="field in group.fields.filter(f=>rosterDetailKeys.includes(f))" :key="field">
            <dt>{{ detailLabel(field) }}</dt><dd>{{ field==='department_id' ? rosterDepartment(detail) : detailValue(field,detail[field]) }}</dd>
          </template></dl>
        </section>
        <RosterVerificationHistory v-if="detailOpen && detail.verification_history_for_assignment" :key="'verify-'+detail.verification_history_for_assignment" :assignment="detail.verification_history_for_assignment"/>
        <RosterGradeHistory v-if="detailOpen && detail.grade_history_for_assignment" :key="'grade-'+detail.grade_history_for_assignment" :assignment="detail.grade_history_for_assignment" />
        <RosterWages v-if="detailOpen && detail.wages_for_assignment" :key="detail.wages_for_assignment" :assignment="detail.wages_for_assignment" :employee="detail.full_name || '本次任用'" />
        <PayrollIncomeCalendar v-if="detailOpen && detail.income_calendar" :key="'income-'+detail.income_calendar.assignment_id"
          :source="'/api/hr/employees/'+detail.income_calendar.assignment_id+'/income-calendar/'" :initial-month="detail.income_calendar.period_month" />
        <RosterSocialBills v-if="detailOpen && detail.social_for_assignment" :key="'social-'+detail.social_for_assignment" :assignment="detail.social_for_assignment" :last-day="detail.left_on" :employee="detail.full_name || '本次任用'" />
        <RosterProjects v-if="detailOpen && detail.projects_for_assignment" :key="detail.projects_for_assignment"
          :assignment="detail.projects_for_assignment" :can-link="detail.can_link_projects" />
      </template>
      <dl v-else class="record-fields"><template v-for="item in detailItems" :key="item.key"><dt>{{ item.label }}</dt><dd><AdoptedSource v-if="sourceTitle(resource.path,item.key)" :path="resource.path" :field="item.key" :row="detail"/><template v-else>{{ item.value }}</template></dd></template></dl>
      <RentRooms v-if="Array.isArray(detail.rent_rooms)" :model-value="detail.rent_rooms" readonly />
      <InvoiceProjectBasis v-if="isInvoice && detailOpen && invoiceBasisAllowed && Number.isSafeInteger(detail.project_id) && detail.business_period_month"
        :key="detail.id" :project-id="detail.project_id" :month="detail.business_period_month" />
      <p v-if="isMonthMetric && typeof detail.implied_refund_rate === 'string' && detail.implied_refund_rate !== '***'">
        月度退款率按本版「（GMV − 最终 GSV）÷ GMV」计算。
      </p>
      <p v-else-if="isMonthMetric && detail.implied_refund_rate === null && typeof detail.total_gmv === 'string' && /^0(?:\.0+)?$/.test(detail.total_gmv)">
        本版 GMV 为 0，无法作为退款率的分母。
      </p>
      <section v-if="isLiveInterval && detail.cumulative">
        <h3>累计读数依据</h3>
        <p>{{detail.cumulative.series}} · 累计起点 {{formatDateTime(detail.cumulative.since)}}</p>
        <dl class="record-fields">
          <template v-for="name in ['gmv','ad_spend']" :key="name">
            <template v-if="detail.cumulative[name]"><dt>{{name==='gmv'?'成交金额':'投放金额'}}（期初 → 期末）</dt><dd>{{formatDecimal(detail.cumulative[name].opening)}} → {{formatDecimal(detail.cumulative[name].closing)}}</dd></template>
          </template>
        </dl>
      </section>
      <ViolationEntry v-if="resource.menu==='pm.violation.menu.manage'" :detail="detail" @saved="id=>{load(1);showDetail({id})}" @original="id=>showDetail({id})" />
      <p v-if="resource.menu==='pm.violation.menu.manage' && !detail.rule_basis && violationGuidance[detail.level_code]">
        等级处置参考 · {{ violationGuidance[detail.level_code] }}</p>
      <PayrollIncomeCalendar v-if="isPayroll && detailOpen && detail.income_calendar" :key="detail.id"
        :source="'/api/hr/payroll/'+detail.id+'/income-calendar/'" :payroll="detail.id"
        :initial-month="detail.income_calendar.period_month" @open="id=>showDetail({id})" />
      <PayrollGrossComposition v-if="isPayroll && detail.gross_composition" :composition="detail.gross_composition" :gross="detail.gross_amount" />
      <PayrollWageSource v-if="isPayroll && detail.adopted_wages" :segments="detail.adopted_wages" />
      <PayrollPerformanceSources v-if="isPayroll && detail.adopted_performance_adjustments" :key="detail.id"
        :sources="detail.adopted_performance_adjustments" />
      <PayrollSocialSource v-if="isPayroll && detail.adopted_social_bill" :bill="detail.adopted_social_bill"
        :deducted="detail.personal_social_amount" />
      <section v-for="section in detailTables" :key="section.title">
        <h3>{{ section.title }}</h3>
        <template v-if="isReimbursement && compact && section.key==='lines' && section.rows.length">
          <article v-for="(line,index) in section.rows" :key="line.approved_line_no ?? index"
            class="receipt-line" :aria-label="'费用明细 '+(index+1)">
            <dl class="record-fields"><template v-for="field in expenseHighlights.filter(key=>Object.hasOwn(line,key))" :key="field">
              <dt>{{field==='remark' && line.subcategory_code==='OTHER' ? '其他费用备注' : detailLabel(field)}}</dt>
              <dd>{{detailValue(field,line[field])}}</dd>
            </template></dl>
            <details v-if="otherLineFields(line).length"><summary>查看本行其他明细</summary>
              <dl class="record-fields"><template v-for="field in otherLineFields(line)" :key="field">
                <dt>{{detailLabel(field)}}</dt><dd>{{detailValue(field,line[field])}}</dd>
              </template></dl>
            </details>
          </article>
        </template>
        <p v-else-if="isReimbursement && compact && section.key==='payment_history' && !section.rows.length">暂无可查看的付款记录。</p>
        <a-table v-else v-table-scroll="section.title+'表格'" size="small" :columns="tableColumns(section.rows)" :data-source="section.rows" :pagination="false" :row-key="(row:Row)=>row.id ?? section.rows.indexOf(row)" :scroll="{x:'max-content'}">
          <template #bodyCell="{column,record}">
            <template v-if="isRelease && column.key==='release_crew'">
              <ScheduleCrew v-if="record.release_crew?.length" :people="record.release_crew" />
            </template>
            <template v-else-if="column.key==='open_finance_original'">
              <a-button v-if="originalResource(record)" type="link" :data-finance-original="record.source_resource+':'+record.source_id"
                @click="openFinanceOriginal(record)">查看原单</a-button>
            </template>
            <a-button v-else-if="resource.menu==='pm.month_result.menu.manage' && column.key==='open_source' && Number.isSafeInteger(record.open_source) && detail && Number.isSafeInteger(detail.id)" type="link"
              @click="showDetail(detail,record.open_source)">打开原始依据</a-button>
            <a-button v-else-if="(isMonthMetric || resource.menu==='pm.month_result.menu.manage') && section.title==='历次确认版本' && column.key==='revision_no' && Number.isSafeInteger(record.id)" type="link"
              :aria-label="(isMonthMetric ? '查看月报版本 ' : '查看月结版本 ')+record.revision_no" @click="showDetail(record)">查看版本 {{record.revision_no}}</a-button>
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
/* 手机沿用原有工具栏流式排列。桌面将账期与状态条件单独成行。 */
@media(max-width:760px){.ledger-scope {display:contents}}
/* 每个已配置的手机页面按本页 phone 与 wide 编排字段。原单元格保留操作、来源与授权裁剪。 */
.compact-ledger .phone-records :deep(.ant-table-content) { max-height:none; overflow:visible!important; }
.phone-records :deep(table) { display:block; min-width:0!important; width:100%!important; }
.phone-records :deep(colgroup) { display:none; }
.phone-records :deep(thead) { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
.phone-records :deep(tbody) { display:block; }
.phone-records :deep(tr.ant-table-row) { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); align-items:start; gap:var(--space-2) var(--space-3); padding:var(--space-3); border-top:1px solid var(--line); }
.phone-records :deep(tr.ant-table-row>td.ant-table-cell) { display:block; position:static!important; min-width:0; width:auto!important; padding:0; border:0; box-shadow:none; white-space:normal; overflow-wrap:anywhere; }
.phone-records :deep(td[data-label]::before) { display:block; content:attr(data-label); margin-bottom:2px; color:var(--muted); font-size:var(--el-font-size-extra-small); font-weight:var(--fw-regular); }
.phone-records :deep(.full-field),.phone-records :deep(.ledger-operation) { grid-column:1/-1; }
.phone-records :deep(.ant-table-measure-row),.phone-records :deep(.ant-table-cell-fix-right-first::after) { display:none; }
.phone-records :deep(.ledger-operation .row-actions) { justify-content:flex-end; }
.phone-records .ledger-cell { max-inline-size:100%; }
.identity-table :deep(.ant-table-cell){white-space:normal;overflow-wrap:anywhere}
.name-origin{margin-inline-start:.35rem;color:var(--text-muted,#627087);font-size:.75rem;white-space:nowrap}
.amount-sources summary{color:var(--el-color-primary,#165dff);cursor:pointer;font-variant-numeric:tabular-nums}
.amount-sources[open]{text-align:start}
.attribution-cards article{padding:var(--space-4);border-top:1px solid var(--line);overflow-wrap:anywhere}
.attribution-cards article p{margin:var(--space-1) 0;color:var(--muted)}
.attribution-cards dl{display:grid;gap:var(--space-1);margin:var(--space-3) 0}
.attribution-cards dl div{display:flex;justify-content:space-between;gap:var(--space-3)}
.attribution-cards dd{margin:0;font-variant-numeric:tabular-nums}
.pay-context {display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin:0 0 12px;color:var(--muted);font-size:13px}
.receipt-line {padding:8px 0;border-block-start:1px solid var(--line);overflow-wrap:anywhere}
.receipt-line .record-fields {margin:4px 0}
.receipt-line summary {cursor:pointer;color:var(--primary)}
.shift-query-empty { margin:0; padding:24px 16px; text-align:center; color:var(--muted); }
.month-total-note {margin:0 16px 12px;color:var(--muted)}
.record-fields {display:grid;grid-template-columns:fit-content(42%) minmax(0,1fr);gap:12px clamp(8px,3vw,24px);overflow-wrap:anywhere}
.record-fields dt {color:var(--muted)}
.record-fields dd {margin:0}
.income-payment {display:grid;justify-items:start;gap:3px}
.income-payment dl {display:grid;grid-template-columns:auto 1fr;gap:2px 12px;width:100%;margin:0}
.income-payment dt,.payment-state {color:var(--muted)}
.income-payment dd {margin:0;text-align:right;font-variant-numeric:tabular-nums}
.income-payment button {padding-inline:0}
details[open] {inline-size:min(65vw,26rem);white-space:normal}
.invoice-upload input {max-inline-size:100%}
.ledger-filters {display:flex;flex-wrap:wrap;align-items:center;gap:10px;max-width:100%}
.ledger-loading > div { display:grid;grid-template-columns:2fr 1fr 1fr;align-items:center;gap:24px;height:44px;padding:0 16px;border-top:1px solid var(--el-border-color-light) }
.ledger-loading i { height:8px;max-width:70%;background:var(--el-fill-color);border-radius:var(--radius-xs) }
/* 表格开启横向滚动时组件会写入内联 overflow-y:hidden，限高区域需独立纵向滚动。 */
.ledger-panel :deep(.ant-table-content) {max-height:max(320px,65dvh);overflow-y:auto!important;scroll-padding-top:48px}
.ledger-panel:not(.compact-ledger) .project-table :deep(.ant-table-content) {max-height:clamp(320px,100dvh - 300px,65dvh)}
.ledger-panel :deep(.ant-table-thead > tr > th) {position:sticky;top:0;z-index:2;background:var(--el-fill-color-light)}
.ledger-panel :deep(.ant-table-thead > tr > th.ant-table-cell-fix-right) {z-index:3}
.ledger-filters label {display:flex;flex-wrap:wrap;align-items:center;gap:6px;max-width:100%}
.ledger-filters :is(input,select) {border:1px solid var(--line);border-radius:6px;padding:4px 6px;color:inherit;background:var(--surface);font:inherit;max-width:100%}
.income-search,.adjustment-search {padding:0 16px 12px}
.adjustment-search {align-items:end}
.adjustment-search label {display:grid;gap:4px}
.adjustment-search :is(input,select) {box-sizing:border-box;width:10rem;min-width:0;min-height:36px}
.adjustment-query-actions {display:flex;flex-wrap:wrap;gap:8px}
.compact-ledger .adjustment-search {display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
.compact-ledger .adjustment-search :is(input,select) {width:100%}
.compact-ledger .adjustment-query-actions {grid-column:1/-1}
.income-search select {max-inline-size:min(100%,20rem)}
.compact-ledger :is(.income-search,.adjustment-search) {padding-inline:12px}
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
.opening-group {grid-column:1/-1;font-size:15px;margin:4px 0 0;padding-top:12px;border-top:1px solid var(--line)}
.opening-group:first-child {padding:0;border:0}
.opening-fields {gap:12px 16px}
.opening-fields :deep(.ant-form-item) {margin-bottom:0}
.hire-note,.hire-tip,.hire-kind {font-size:13px;color:var(--muted);font-weight:400}
.hire-note {margin:0 0 12px}
.hire-kind {margin-inline-start:8px}
.hire-tip {grid-column:1/-1;margin:0}
.hire-note strong {color:var(--el-color-danger)}
.hire-note .current-no {color:inherit;overflow-wrap:anywhere}
.hire-errors {display:flex;align-items:center;gap:4px 10px;flex-wrap:wrap;margin-bottom:12px;padding:10px 12px;
  border-radius:var(--radius-md);background:var(--el-color-danger-light-9);color:var(--el-color-danger-text);font-size:13px}
.hire-errors button {color:inherit;font:inherit;text-decoration:underline;cursor:pointer;border:0;background:transparent;padding:1px 0}
.project-cell {min-width:9rem;max-width:18rem;white-space:normal;overflow-wrap:anywhere;display:grid;gap:2px}
.health-project {margin:0 0 16px;font-size:18px;overflow-wrap:anywhere}
.project-cell button {border:0;background:transparent;color:var(--primary);cursor:pointer;text-align:start;padding:4px 0;font:inherit}
.project-cell button:hover {text-decoration:underline}
.project-cell .project-name {font-weight:600;color:var(--ink)}
.project-cell div {display:flex;gap:16px}
@media(max-width:760px){.project-cell button {min-height:44px}}
</style>
