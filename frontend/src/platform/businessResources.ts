/** 正式业务路由和表单字段。每个页面只使用服务端返回的可读字段、可写字段和动作。 */
import { formatDateTime } from '../shared/dateTime'

export interface Resource {
  system: string; name: string; menu: string; path: string; api: string; columns: string[]; fields: string[]
  optional: string[]; createLabel: string; identity?: string; supportsPeriodFilter?: boolean
}
function entry(system: string, key: string, slug: string, name: string, columns: string, fields: string, optional = '', createLabel = '新建', identity?: string): Resource {
  return { system, name, menu: system + '.' + key + '.menu.' + (system === 'finance' ? 'list' : 'manage'),
    path: '/' + system + '/' + slug, api: '/api/' + system + '/' + slug + '/', columns: columns.split(' '),
    fields: fields.split(' ').filter(Boolean), optional: optional.split(' ').filter(Boolean), createLabel, identity }
}
export const businessResources: Resource[] = [
  entry('hr','department','departments','组织部门','name code parent_id is_active','code name parent_id','parent_id','新建部门'),
  entry('hr','position','positions','岗位管理','name code department_id is_active','department_id code name','','新建岗位'),
  entry('hr','employee','employees','员工花名册','full_name employee_no hired_on left_on department_id position_name employment_type_code','full_name employee_no hired_on department_id position_id employment_type_code','employee_no','登记入职','employee_id'),
  { ...entry('hr','payroll','payroll','工资结果','period_month employee_no employee_name department_name batch_code batch_revision net_amount currency_code confirmed_at',''), supportsPeriodFilter: true },
  entry('pm','client','clients','客户档案','name client_code short_name status_code','name short_name','short_name','新建客户'),
  entry('pm','room','rooms','直播间','name room_code is_active','room_code name','','新建直播间'),
  entry('pm','project','projects','项目档案','name project_code client_id department_id starts_on status_code','name client_id department_id starts_on room_ids leader_id host_ids target_month target_gsv target_settlement target_roi base_service_fee commission_rate','','创建项目'),
  entry('pm','project_room','project-rooms','项目直播间','id project_id room_id valid_from valid_to',''),
  entry('pm','member','members','直播间成员','id project_room_id employee_id role_code valid_from valid_to','project_room_id employee_id role_code valid_from valid_to','valid_to','绑定成员'),
  entry('pm','shift','shifts','排班','business_date shift_code project_room_id planned_start_at planned_end_at status_code','project_room_id shift_code business_date planned_start_at planned_end_at host_id','','创建排班'),
  entry('pm','reading','readings','项目经营读数','business_date project_id project_room_id captured_at gmv ad_spend gsv status_code','project_room_id business_date captured_at gmv ad_spend gsv','gmv ad_spend gsv','录入经营读数'),
  entry('pm','month_metric','monthly-metrics','月度经营指标','period_month project_id revision_no requires_source_review total_gmv total_ad_spend final_gsv implied_refund_rate live_duration_seconds',''),
  entry('pm','month_result','month-results','项目月结','period_month project_id revision_no requires_source_review result_basis_code income_basis_code selected_income_amount business_cost labor_cost management_cost sales_expense total_cost profit_amount',''),
  entry('finance','receivable','receivables','正式应收','receivable_no project_id amount balance recognized_on due_on age_days overdue_days aging_bucket status_code source_record_key','project_id receivable_no amount recognized_on due_on source_record_key','','登记应收'),
  entry('finance','receipt','receipts','回款记录','financial_record_key project_id collection_amount occurred_at business_period_month settlement_period_month status_code revision_no','project_id financial_record_key collection_amount occurred_at business_period_month settlement_period_month','','添加回款'),
  entry('finance','reimbursement','reimbursements','费用报销','voucher_no company_name department_id applicant_id reimbursement_date total_amount status_code','company_name department_id applicant_id reimbursement_date voucher_no attachment_count over_budget_reason lines','over_budget_reason','填写报销单'),
  entry('finance','invoice','invoices','开票台账','invoice_no project_id buyer_name issued_on gross_amount status_code revision_no original_file','project_id business_period_month settlement_period_month issued_on subject_code issuer_name invoice_type invoice_code invoice_no net_amount tax_amount gross_amount source_record_key','invoice_code net_amount tax_amount','登记开票'),
]
export const labels: Record<string,string> = {
  left_on:'最后在职日',ends_on:'结束日期',approval_history:'签审记录',approval_round:'审批轮次',corrections:'金额更正记录',movements:'核销流水',
  replacement_room_id:'新直播间',action:'办理操作',actor_id:'经办账号编号',created_at:'办理时间',from_state:'办理前状态',to_state:'办理后状态',snapshot:'当时的报销单',correction_reason:'办理说明',
  id:'记录编号',role_code:'成员角色', employee_id:'员工', name:'名称', code:'编码', parent_id:'上级部门', is_active:'启用状态', department_id:'部门',
  full_name:'姓名', employee_no:'工号', hired_on:'入职日期', position_id:'岗位', position_name:'岗位名称', employment_type_code:'用工类型',
  short_name:'简称', client_code:'客户编号', room_code:'直播间编号', project_code:'项目编号', client_id:'客户', starts_on:'开始日期',
  room_ids:'项目直播间', leader_id:'负责人', host_ids:'项目主播', target_month:'目标月份', target_gsv:'首月 GSV 目标（元）',
  target_settlement:'首月结算目标（元）', target_roi:'首月 ROI 目标', base_service_fee:'基础服务费（元）', commission_rate:'佣金率（小数）',
  project_id:'项目',room_id:'直播间',valid_from:'生效日期',valid_to:'结束日期',project_room_id:'项目直播间绑定', shift_code:'班次',
  business_date:'业务日期',planned_start_at:'计划开始时间（北京时间）',planned_end_at:'计划结束时间（北京时间）',host_id:'主播',
  status_code:'状态', receivable_no:'应收单号',amount:'金额（元）',balance:'未核销余额（元）',recognized_on:'确认日期',due_on:'到期日',source_record_key:'来源单号',
  age_days:'账龄（天）',overdue_days:'逾期天数',aging_bucket:'账龄区间',
  financial_record_key:'到账凭证号', collection_amount:'到账金额（元）',occurred_at:'实际到账时间（北京时间）', business_period_month:'业务月份',settlement_period_month:'结算月份',revision_no:'版本',
  company_name:'公司名称',applicant_id:'报销人',reimbursement_date:'报销日期',voucher_no:'报销单号',attachment_count:'附单张数',over_budget_reason:'超支原因',
  total_amount:'合计金额（元）',lines:'费用明细',category_code:'一级科目',subcategory_code:'二级科目',description:'费用事由',invoice_count:'发票张数',
  remark:'备注',month_reimbursement_total:'本月报销总额（元）',month_budget:'本月预算（元）',used_budget:'已使用预算（元）',
  receipt_id:'到账凭证',allocation_id:'原核销流水',effective_on:'生效日期',refund_id:'退款凭证',kind:'流水类型',line_no:'行号',
  period_month:'所属月份', employee_name:'员工姓名', department_name:'部门名称', batch_code:'工资批次', batch_revision:'批次版本',
  net_amount:'实发金额', currency_code:'币种', confirmed_at:'确认时间（北京时间）', captured_at:'采集时间（北京时间）',
  gmv:'GMV（元）', ad_spend:'广告消耗（元）', gsv:'GSV（元）', total_gmv:'总 GMV（元）', total_ad_spend:'总广告消耗（元）',
  final_gsv:'最终 GSV（元）', implied_refund_rate:'推算退款率', live_duration_seconds:'直播时长（秒）',
  requires_source_review:'来源复核', result_basis_code:'月结口径', income_basis_code:'收入口径', selected_income_amount:'采用收入（元）', business_cost:'主营业务成本（元）',
  labor_cost:'人工成本（元）', management_cost:'管理费用（元）', sales_expense:'销售费用（元）', total_cost:'总成本（元）', profit_amount:'利润（元）',
}

export const options: Record<string, Record<string,string>> = {
  aging_bucket:{CURRENT:'未逾期',DAYS_01_30:'逾期 1～30 天',DAYS_31_60:'逾期 31～60 天',DAYS_61_90:'逾期 61～90 天',DAYS_91_PLUS:'逾期 91 天及以上',SETTLED:'已结清'},
  employment_type_code:{ REGULAR:'正式员工', PROBATION:'试用期', INTERN:'实习生', PART_TIME:'兼职' },
  role_code:{HOST:'主播',CONTROL:'场控'},
  shift_code:{ A:'A 班',B:'B 班',C:'C 班',D:'D 班',E:'E 班' },
  category_code:{ LABOR:'人工成本',BUSINESS:'主营业务成本',MANAGEMENT:'管理费用',SALES:'销售费用',FINANCIAL:'财务费用',TAX:'营业税金及附加',NON_OPERATING:'营业外支出' },
  subcategory_code:{ EQUIPMENT:'设备采购',TRAVEL:'差旅费用',OFFICE:'办公费用',ENTERTAINMENT:'招待费用',RENT_UTILITIES:'房租水电',BENEFITS:'福利及补贴',
    ALLOCATION_DEPRECIATION:'分摊及设备折旧',LIVE_SUPPLIES:'直播耗材采购',OTHER:'其他费用' },
}
export const relations: Record<string,string> = {
  room_id:'/pm/rooms',replacement_room_id:'/pm/rooms',
  employee_id:'/hr/employees',parent_id:'/hr/departments',department_id:'/hr/departments',position_id:'/hr/positions',client_id:'/pm/clients',
  room_ids:'/pm/rooms',project_id:'/pm/projects',leader_id:'/hr/employees',host_ids:'/hr/employees',host_id:'/hr/employees',applicant_id:'/hr/employees',
  project_room_id:'/pm/project-rooms',receipt_id:'/finance/receipts',
}
export function display(key: string, value: unknown) {
  if (value === null || value === undefined || value === '') return '—'
  // 保留授权服务给出的脱敏标记，按字段口径区分时刻和月首日期。
  if (value === '***') return value
  if (key.endsWith('_at')) return formatDateTime(value)
  if (key.endsWith('_month') && typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) return value.slice(0, 7)
  if (key === 'requires_source_review' && typeof value === 'boolean') return value ? '待复核' : '有效'
  if (typeof value === 'boolean') return value ? '有效' : '停用'
  if (['status_code','kind','from_state','to_state'].includes(key)) {
    const names: Record<string,string> = { DRAFT:'草稿',CONFIRMED:'已确认',INCOMPLETE:'待补齐',VOID:'已作废',ONGOING:'进行中',ENDED:'已结束',ALLOCATE:'核销',REVERSE:'冲回' }
    const states:Record<string,string>={ACTIVE:'启用',INACTIVE:'停用',DEPARTMENT:'待部门经理审批',LEADER:'待分管领导审批',FINANCE:'待财务审批',
      GENERAL:'待总经理审批',RETURNED:'已退回',APPROVED:'审批通过',DISCARDED:'已删除',CANCELLED:'已取消',PENDING:'待审批',REJECTED:'已驳回'}
    return names[String(value)] ?? states[String(value)] ?? String(value)
  }
  return options[key]?.[String(value)] ?? String(value)
}
export const lineFields = ['project_id','category_code','subcategory_code','description','amount','invoice_count','month_reimbursement_total','month_budget','used_budget','remark']
export const commandNames: Record<string,string> = { confirm:'确认', allocate:'核销', reverse:'冲回' }
export const commandFields: Record<string,string[]> = { confirm:[],allocate:['receipt_id','effective_on','amount'], reverse:['allocation_id','refund_id','effective_on','amount'] }


