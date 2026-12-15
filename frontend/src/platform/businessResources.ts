/** 正式业务路由和表单字段。每个页面只使用服务端返回的可读字段、可写字段和动作。 */
import { rosterExtras, rosterLabels } from './rosterFields'
import { closeReviewLabels } from './closeReviewActions'
import { payrollProcessingLabels } from './payrollProcessingActions'
import { formatDateTime } from '../shared/dateTime'
import { formatDecimal } from '../shared/decimal'

export interface Resource {
  system: string; name: string; menu: string; path: string; api: string; columns: string[]; fields: string[]
  optional: string[]; createLabel: string; identity?: string; supportsPeriodFilter?: boolean
}
function entry(system: string, key: string, slug: string, name: string, columns: string, fields: string, optional = '', createLabel = '新建', identity?: string): Resource {
  return { system, name, menu: system + '.' + key + '.menu.' + (system === 'finance' ? 'list' : 'manage'),
    path: '/' + system + '/' + slug, api: '/api/' + system + '/' + slug + '/', columns: columns.split(' '),
    fields: fields.split(' ').filter(Boolean), optional: optional.split(' ').filter(Boolean), createLabel, identity }
}
export const budgetLabels:Record<string,string> = {
  period_month:'目标月份', target_gsv:'GSV 目标（元）', target_settlement:'结款目标（元）', target_roi:'ROI 目标（倍）',
  id:'目标编号', submitted_on:'登记日期', status_code:'登记状态', revision_no:'目标版本',
  supersedes_id:'上一版本编号', is_effective:'当月采用版本',
  budget_rule:'目标分解方式', change_reason:'更正原因', business_date:'有效自然日',
}
export const adjustmentLabels:Record<string,string> = {
  id:'调整单号',business_month:'绩效归属月',result_id:'原绩效编号',result_kind:'绩效类别',result_version:'原绩效版本',
  original_amount:'原绩效金额（元）',amount:'增减金额（元）',reason:'调整原因',period_month:'发放月',
  submitted_by:'登记人',approved_by:'确认人',original_payroll_id:'原工资单号',
}
export const wageEntryLabels:Record<string,string> = {id:'奖扣编号',period_month:'工资所属月',assignment_id:'计薪任职',
  revision_no:'版本',supersedes_id:'前版编号',entry_kind:'奖扣类型', entry_amount:'奖扣金额（元）',reason:'奖扣依据',source_record_key:'原单行号'}
export const businessResources: Resource[] = [
  entry('finance','settings','settings','财务配置','project_name performance_month confirmation_month payment_month cost_month',''),
  entry('finance','expense_mapping','expense-mappings','经营报表科目','entity_name source_key effective_month item_code revision_no',''),
  entry('finance','company_report','company-reports','公司经营月报','period_month revision_no summary sources reason',''),
  entry('finance','financial_statement','financial-statements','财务报表归档','subject_code kind period_end revision_no status',''),
  entry('finance','operating_expenses','operating-expenses','经营费用月报','period_month entity summary sources',''),
  { ...entry('finance','manual_expense','manual-expenses','经营费用补录',
    'entity_name voucher_no voucher_line period_month expense_subject project_detail amount bearer_code project_name department_name revision_no status_code source_reference',
    'entity_name voucher_no voucher_line period_month expense_subject amount bearer_code project_id project_detail department_id rent_rooms source_reference',
    'project_id project_detail department_id rent_rooms','登记费用原单'), supportsPeriodFilter:true },
  {...entry('hr','wage_entry','wage-entries','工资奖扣',
    'id period_month employee_name entry_kind entry_amount source_record_key reason revision_no supersedes_id status_code confirmed_at',
    'period_month assignment_id entry_kind entry_amount source_record_key reason','','登记工资奖扣'),supportsPeriodFilter:true},
  entry('hr','wage_standard','wage-settings','薪资设置','full_name employee_no department_id position_name position_grade_level',''),
  entry('hr','performance_adjustment','performance-adjustments','手工绩效调整',
    'id employee_name business_month result_id original_amount amount reason period_month status_code submitted_by approved_by original_payroll_id',
    'result_id amount reason','','登记绩效调整'),
  entry('pm','schedule_release','schedule-releases','排班发布','project_name project_id date_from date_to revision_no published_at publish_note',
    'project_id date_from date_to shift_revisions publish_note','publish_note','发布排班'),
  {...entry('pm','monthly_target','monthly-targets','项目月度目标',
    'project_name project_id period_month revision_no status_code is_effective target_gsv target_settlement target_roi',
    'project_id period_month target_gsv target_settlement target_roi','','填报月度目标'), supportsPeriodFilter:true},
  entry('hr','commission_scheme','performance-schemes','绩效方案','plan_name basis rule',''),
  entry('hr','achievement','achievements','项目人员业绩','project_name employee_name positions roles personal_gsv roi attendance rank',''),
  { ...entry('hr','attendance_month','attendance-months','月度出勤','id period_month employee_name employee_no unit_code required_units credited_units rest_units status_code revision_no source_reference supersedes_id adjustment_reason',
    'period_month assignment_id unit_code required_units credited_units rest_units source_reference','credited_units rest_units','登记月度出勤'), supportsPeriodFilter:true },
  entry('hr','payroll_run','payroll-runs','工资核算','id period_month employee_name department_name batch_code batch_revision status_code attendance_id wage_sources performance_ids adjustment_ids gross_amount gross_confirmed_at social_input_id tax_input_id tax_amount net_amount confirmed_at','period_month assignment_id performance_ids adjustment_ids performance_merge_basis','performance_ids adjustment_ids performance_merge_basis','试算工资'),
  entry('hr','employee_cost','employee-costs','人员月成本','id period_month employee_name revision_no status_code cost_amount payroll_record_ids social_input_id incomplete_reason','payroll_record_ids social_input_id prior_cost_id change_reason','prior_cost_id change_reason','核算人员成本'),
  { ...entry('pm','close_review','close-reviews','项目月结核对','period_month project_name income_basis labor_basis expense_basis source_issue base_result_id',''), supportsPeriodFilter:true },
  entry('pm','labor_share','labor-shares','项目人工分摊','period_month employee_name personnel_group_code project_name project_id method_code numerator denominator allocated_amount needs_review allocation_batch_id revision_no cost_id cost_version payroll_versions social_versions','cost_id remainder_project_id prior_batch_id change_reason','remainder_project_id prior_batch_id change_reason','按实播确认分摊'),
  // 编码由服务端在保存时分配，列表保留只读列，供批量导入时核对。
  entry('hr','department','departments','组织部门','name code parent_id hierarchy_level is_active','name parent_id','parent_id','新建部门'),
  entry('hr','position','positions','岗位管理','name code department_id default_grade_level is_active','department_id name default_grade_level','default_grade_level','新建岗位'),
  entry('hr','employee','employees','员工花名册','full_name employee_no account_id hired_on left_on department_id position_name employment_type_code',
    ['full_name','hired_on','department_id','position_id','employment_type_code',...rosterExtras].join(' '),rosterExtras.join(' '),'登记入职','employee_id'),
  { ...entry('hr','payroll','payroll','工资结果','period_month employee_no employee_name department_name batch_code batch_revision gross_amount net_amount currency_code confirmed_at',''), supportsPeriodFilter: true },
  entry('pm','client','clients','客户档案','name client_code short_name status_code','name short_name','short_name','新建客户'),
  entry('pm','room','rooms','直播间','name room_code is_active','room_code name','','新建直播间'),
  entry('pm','project','projects','项目档案','name project_code client_id department_id starts_on status_code health_code',
    'name client_id department_id room_ids leader_id host_ids starts_on ends_on opening_status assessment_note base_service_fee commission_rate commission_amount commission_note target_month target_gsv target_settlement target_roi',
    'ends_on opening_status assessment_note commission_rate commission_amount commission_note','创建项目'),
  entry('pm','project_room','project-rooms','项目直播间','id project_id room_id valid_from valid_to',''),
  entry('pm','member','members','直播间成员','id project_room_id employee_id role_code valid_from valid_to status_code','project_room_id employee_id role_code valid_from valid_to','valid_to','绑定成员'),
  entry('pm','shift','shifts','排班','business_date shift_code project_name project_room_id planned_start_at planned_end_at status_code',
    'project_room_id shift_code business_date planned_start_at planned_end_at host_id second_host_id control_id host_share_percent second_host_share_percent',
    'second_host_id control_id host_share_percent second_host_share_percent','创建排班'),
  entry('pm','reading','readings','项目经营读数','business_date project_id project_room_id captured_at gmv ad_spend gsv status_code','project_room_id business_date captured_at gmv ad_spend gsv','gmv ad_spend gsv','录入经营读数'),
  entry('pm','live_session','live-sessions','实播场次','id project_room_id business_date actual_start_at actual_end_at planned_shift_id revision_no supersedes_id correction_reason status_code','project_room_id business_date actual_start_at actual_end_at planned_shift_id','planned_shift_id','登记实播场次'),
  entry('pm','participant','participants','实播参与段','id session_id member_id employee_id role_code joined_at left_at performance_share revision_no supersedes_id correction_reason status_code','session_id member_id joined_at left_at performance_share','performance_share','登记参与段'),
  entry('pm','live_interval','live-intervals','场次经营区间','id session_id interval_start_at interval_end_at gmv ad_spend source_reference revision_no supersedes_id correction_reason status_code','session_id interval_start_at interval_end_at gmv ad_spend source_reference','gmv ad_spend','登记区间读数'),
  entry('pm','violation','violations','班次违规','business_date shift_code occurred_at occurrence_count level_code status_code',''),
  entry('pm','attribution','attributions','个人业绩归因','id participant_id session_metric_id personal_gmv personal_gsv personal_ad_spend source_reference revision_no supersedes_id correction_reason status_code','participant_id session_metric_id personal_gmv personal_gsv personal_ad_spend source_reference','personal_gmv personal_gsv personal_ad_spend','登记个人归因'),
  entry('pm','host_report','host-report','主播数据查询','employee_id employee_name department_name project_name employment_type live_hours segment_count',''),
  entry('pm','host_external_rank','host-external-ranks','主播外部排名','project_name source_name metric revision_no',''),
  entry('pm','self_gsv','self-gsv','个人 GSV 登记','business_date project_name room_name role_code',''),
  entry('pm','project_exception','project-exceptions','项目异常','title project_name month status assignee_label due_on',''),
  entry('pm','revenue_board','revenue-board','项目收入看板','period_month project_name department_name project_status settlement_no recognized_income',''),
  entry('pm','month_metric','monthly-metrics','月度经营指标','period_month project_name department_name project_id revision_no requires_source_review total_gmv total_ad_spend final_gsv implied_refund_rate live_duration_seconds',''),
  entry('pm','month_result','month-results','项目月结','period_month project_id revision_no requires_source_review result_basis_code income_basis_code selected_income_amount business_cost labor_cost management_cost sales_expense total_cost profit_amount',''),
  { ...entry('finance','income','income','结算收入台账','settlement_no project_id business_period_month settlement_period_month settled_at settlement_amount net_settlement_amount recognized_income_amount revision_no status_code source_reference','project_id settlement_no business_period_month settlement_period_month settled_at settlement_amount net_settlement_amount recognized_income_amount source_reference','settlement_amount net_settlement_amount','登记收入结算'), supportsPeriodFilter:true },
  { ...entry('finance','project_income','project-income','项目月收入台账','row_number department_name project_name project_code planned_gsv actual_gsv planned_settlement actual_settlement penalty_amount recognized_income income_status invoice_status remaining_invoice_amount received_amount remaining_amount payment_status',''), supportsPeriodFilter:true },
  entry('finance','project_labor','project-labor','项目人工成本报表','project_name selected_income_amount labor_cost labor_percent',''),
  { ...entry('finance','reconciliation','reconciliation','项目月度对账','project_name period_month month_income month_invoiced month_cash received_unbilled month_applied closing_balance',''), supportsPeriodFilter:true },
  entry('finance','bank_entry','bank-entries','银行流水认领','bank_reference payer amount claimed remaining',''),
  entry('finance','invoice_application','invoice-applications','开票申请与交付','buyer amount wanted_on',''),
  entry('finance','collection_follow','collection-follow','应收催收跟进','owner next_on',''),
  entry('finance','payment_queue','payment-queue','今日待付','planned_on',''),
  entry('finance','cash_day','cash-days','日终资金核对','account_ref day',''),
  entry('finance','receivable','receivables','正式应收','receivable_no project_id amount balance recognized_on due_on age_days overdue_days aging_bucket status_code source_record_key settlement_feedback_id','project_id receivable_no amount recognized_on due_on source_record_key settlement_feedback_id','settlement_feedback_id','登记应收'),
  entry('finance','receipt','receipts','回款记录','financial_record_key project_id collection_amount occurred_at business_period_month settlement_period_month status_code revision_no','project_id financial_record_key collection_amount occurred_at business_period_month settlement_period_month','','添加回款'),
  entry('finance','reimbursement','reimbursements','费用报销','voucher_no company_name department_id applicant_id reimbursement_date total_amount status_code','company_name reimbursement_date department_id applicant_id voucher_no attachment_count over_budget_reason lines','over_budget_reason','填写报销单'),
  entry('finance','invoice','invoices','开票台账','invoice_no project_id buyer_name issued_on gross_amount status_code revision_no original_file','project_id business_period_month settlement_feedback_id settlement_period_month issued_on subject_code issuer_name invoice_type invoice_code invoice_no net_amount tax_amount gross_amount initial_adjustment_reason source_record_key','settlement_feedback_id initial_adjustment_reason invoice_code net_amount tax_amount','登记开票'),
]
export const labels: Record<string,string> = {
  date_from:'首个业务日',date_to:'末个业务日',shift_revisions:'班次及版本',published_at:'发布时间',publish_note:'发布备注',
  ...payrollProcessingLabels, ...closeReviewLabels, ...rosterLabels,
  unit_code:'出勤单位',required_units:'应出勤量',credited_units:'计薪实际出勤量',rest_units:'休息量',adjustment_reason:'出勤更正原因',
  commission_project:'提成所属项目',commission_rule:'提成方案',
  plan_name:'方案名称',room_name:'直播间名称',payout_mode:'计薪方式',plan_version_id:'方案版本编号',
  sample_gsv:'试算个人 GSV（元）',sample_spend:'试算个人消耗（元）',expected_roi:'预期 ROI',
  actual_start_at:'实际上播时间',actual_end_at:'实际下播时间',planned_shift_id:'来源排班',session_id:'实播场次',
  member_id:'项目成员',joined_at:'实际参与开始',left_at:'实际参与结束',performance_share:'主播业绩份额（0 至 1）',
  interval_start_at:'区间开始时间',interval_end_at:'区间结束时间',source_reference:'原始来源依据',
  source_line_key:'来源行号',participant_id:'实播参与段',session_metric_id:'场次经营区间',personal_gmv:'个人成交金额 GMV（元）',personal_gsv:'个人 GSV（元）',
  personal_ad_spend:'个人投放消耗（元）',supersedes_id:'上一版本编号',
  settlement_no:'结算单号',settled_at:'结算时间（北京时间）',settlement_amount:'实际结款（元）',net_settlement_amount:'原单确认净结款（元）',recognized_income_amount:'确认收入（元）',
  settlement_feedback_id:'关联结算版本',
  project_name:'项目名称',month_income:'当月最终结款收入（元）',month_invoiced:'本月净开票（元）',month_cash:'本月到账（元）',
  month_applied:'本月净核销（元）',closing_balance:'月末应收余额（元）',received_unbilled:'月末已收待开（元）',
  left_on:'最后在职日',ends_on:'结束日期',approval_history:'签审记录',approval_round:'审批轮次',corrections:'金额更正记录',movements:'核销流水',
  replacement_room_id:'新直播间',action:'办理操作',actor_id:'经办账号编号',created_at:'办理时间',from_state:'办理前状态',to_state:'办理后状态',snapshot:'当时的报销单',correction_reason:'办理说明',
  id:'记录编号',role_code:'成员角色', employee_id:'员工', name:'名称', code:'编码', parent_id:'上级部门', hierarchy_level:'部门级别', is_active:'启用状态', department_id:'部门',
  full_name:'姓名', employee_no:'工号', hired_on:'入职日期', position_id:'岗位', position_name:'岗位名称', employment_type_code:'用工类型',
  health_code:'当前健康灯',
  short_name:'简称', client_code:'客户编号', room_code:'直播间编号', project_code:'项目编号', client_id:'客户', starts_on:'开始日期',
  room_ids:'项目直播间', leader_id:'负责人', host_ids:'项目主播（1–5 人）', target_month:'目标月份', target_gsv:'本月 GSV 目标（元）',
  expected:'确认样例金额（元）',
  target_settlement:'本月结款目标（元）', target_roi:'本月 ROI 目标', base_service_fee:'基础服务费（元）', commission_rate:'佣金率（小数）',
  opening_status:'项目状态', assessment_note:'项目考核标准', commission_amount:'佣金金额（元）', commission_note:'佣金约定原文',
  project_id:'项目',room_id:'直播间',valid_from:'生效日期',valid_to:'结束日期',project_room_id:'项目直播间绑定', shift_code:'班次',
  business_date:'业务日期',planned_start_at:'计划开始时间（北京时间）',planned_end_at:'计划结束时间（北京时间）',host_id:'主播',
  second_host_id:'第二名主播',control_id:'场控',host_share_percent:'主播计划份额（%）',second_host_share_percent:'第二名主播计划份额（%）',
  status_code:'状态', receivable_no:'应收单号',amount:'金额（元）',balance:'未核销余额（元）',recognized_on:'确认日期',due_on:'到期日',source_record_key:'来源单号',
  age_days:'账龄（天）',overdue_days:'逾期天数',aging_bucket:'账龄区间',
  financial_record_key:'到账凭证号', collection_amount:'到账金额（元）',occurred_at:'实际到账时间（北京时间）', business_period_month:'业务月份',settlement_period_month:'结算月份',revision_no:'版本',
  company_name:'公司名称',applicant_id:'报销人',reimbursement_date:'报销日期',voucher_no:'报销单号',attachment_count:'附单张数',over_budget_reason:'超支原因',
  applicant_name_snapshot:'登记时的报销人姓名',department_name_snapshot:'登记时的部门名称',
  total_amount:'合计金额（元）',lines:'费用明细',category_code:'一级科目',subcategory_code:'二级科目',description:'费用事由',invoice_count:'发票张数',
  remark:'备注',month_reimbursement_total:'本月报销总额（元）',month_budget:'本月预算（元）',used_budget:'已使用预算（元）',
  receipt_id:'到账凭证',allocation_id:'原核销流水',effective_on:'生效日期',refund_id:'退款凭证',kind:'流水类型',line_no:'行号',
  period_month:'所属月份', employee_name:'员工姓名', department_name:'部门名称', batch_code:'工资批次', batch_revision:'批次版本',
  net_amount:'实发金额', currency_code:'币种', confirmed_at:'确认时间（北京时间）', captured_at:'采集时间（北京时间）',
  gmv:'GMV（元）', ad_spend:'广告消耗（元）', gsv:'GSV（元）', total_gmv:'总 GMV（元）', total_ad_spend:'总广告消耗（元）',
  final_gsv:'最终 GSV（元）', implied_refund_rate:'月度退款率（推算）', live_duration_seconds:'直播时长（秒）',
  requires_source_review:'来源复核', result_basis_code:'月结口径', income_basis_code:'收入口径', selected_income_amount:'采用收入（元）', business_cost:'主营业务成本（元）',
  labor_cost:'人工成本（元）', management_cost:'管理费用（元）', sales_expense:'销售费用（元）', total_cost:'总成本（元）', profit_amount:'利润（元）',
}

export const options: Record<string, Record<string,string>> = {
  expense_subject:{EQUIPMENT:'设备采购',TRAVEL:'差旅费用',ENTERTAINMENT:'招待费用',RENT_UTILITIES_RENOVATION:'房租水电及装修',
    BENEFITS:'福利及补贴',OFFICE:'办公费用',LIVE_PROPS_PURCHASE:'直播及道具采购',MANAGEMENT_OTHER:'其他管理费用',
    DOUYIN_ADS:'千川投流',SALES_OTHER:'其他销售费用',HANDLING_FEE:'手续费',FINANCIAL_INTEREST:'财务利息',
    TAX_SURCHARGE:'营业税金及附加',NON_OPERATING:'营业外支出',OTHER:'其他费用'},
  project_detail:{TRAVEL:'差旅费用',DEPRECIATION:'固定资产折旧',ENTERTAINMENT:'招待费用',LOW_VALUE:'低值易耗品采购',
    ACTOR:'拍摄演员费用',PROP:'道具费用',RENT:'房租分摊',OTHER:'其他'},
  bearer_code:{PROJECT:'项目承担',ROOMS:'房租按房号分摊',DEPARTMENT:'部门承担',COMPANY:'公司承担',UNASSIGNED:'待核归属'},
  opening_status:{ONGOING:'存续',ENDED:'结束'},
  identity_type_code:{CN_ID:'居民身份证',PASSPORT:'护照',OTHER:'其他证件'},
  sex:{M:'男',F:'女'},
  verified_sex:{M:'男',F:'女'},
  unit_code:{DAY:'天',HOUR:'小时',SESSION:'场次'},
  personnel_group_code:{HOST:'主播', PM:'项目负责人（PM）', CONTROLLER:'场控', CONTENT:'内容', DEPT_MANAGER:'部门经理', MULTI:'多岗',
    MANAGEMENT:'管理层', UNRESOLVED:'分类待确认'},
  method_code:{FULL:'全额归属', LIVE_TIME:'按实播时长', PROJECT_COUNT:'按负责项目数', DEPT_PROJECT_COUNT:'按部门项目数',
    COMPANY_PROJECT_COUNT:'按公司项目数', MANUAL:'人工确认', UNRESOLVED:'待确认'},
  payout_mode:{METRIC_ONLY:'仅核对 ROI，计薪贡献 0 元'},
  aging_bucket:{CURRENT:'未逾期',DAYS_01_30:'逾期 1～30 天',DAYS_31_60:'逾期 31～60 天',DAYS_61_90:'逾期 61～90 天',DAYS_91_PLUS:'逾期 91 天及以上',SETTLED:'已结清'},
  employment_type_code:{ REGULAR:'正式员工', PROBATION:'试用期', INTERN:'实习生', PART_TIME:'兼职' },
  role_code:{HOST:'主播',CONTROL:'场控'},
  shift_code:{ A:'A 班',B:'B 班',C:'C 班',D:'D 班',E:'E 班' },
  level_code:{'1':'1 级','2':'2 级','3':'3 级','4':'4 级','5':'5 级','6':'6 级'},
  action_code:{WARNING:'警告',STOP_STREAM:'停播',REMOVE_LINK:'下链接',CANCEL_PERFORMANCE:'取消业绩',TARGETED:'专项处理'},
  entry_kind:{REWARD:'奖励',PENALTY:'扣罚',OTHER_PENALTY:'其他扣罚'},
  category_code:{ LABOR:'人工成本',BUSINESS:'主营业务成本',MANAGEMENT:'管理费用',SALES:'销售费用',FINANCIAL:'财务费用',TAX:'营业税金及附加',NON_OPERATING:'营业外支出' },
  subcategory_code:{ EQUIPMENT:'设备采购',TRAVEL:'差旅费用',OFFICE:'办公费用',ENTERTAINMENT:'招待费用',RENT_UTILITIES:'房租水电',BENEFITS:'福利及补贴',
    ALLOCATION_DEPRECIATION:'分摊及设备折旧',LIVE_SUPPLIES:'直播耗材采购',RENT_UTILITIES_RENOVATION:'房租水电及装修',
    LIVE_PROPS_PURCHASE:'直播及道具采购',HANDLING_FEE:'手续费',FINANCIAL_INTEREST:'财务利息',OTHER:'其他费用' },
}
// 房间只新增实际执行岗位。原有房间 PM 方案保留其历史角色。
export const roomMemberRoles:Record<string,string> = {HOST:'主播', CONTROL:'场控', CONTENT:'内容', OPERATOR:'运营'}
export const roiPlanRoles:Record<string,string> = {...roomMemberRoles, PM:'历史直播间 PM'}
const memberRoleNames:Record<string,string> = {...roiPlanRoles, PROJECT_LEAD:'项目负责人（PM）', PROJECT_MANAGER:'项目经理',
  MANAGER:'部门经理', GENERAL_MANAGER:'总经理', DEPUTY_GENERAL_MANAGER:'副总经理'}
export const relations: Record<string,string> = {
  manager_employee_id:'/hr/employees',
  assignment_id:'/hr/employees',payroll_record_ids:'/hr/payroll-runs',cost_id:'/hr/employee-costs',prior_cost_id:'/hr/employee-costs',remainder_project_id:'/pm/projects',
  planned_shift_id:'/pm/shifts',session_id:'/pm/live-sessions',member_id:'/pm/members',
  settlement_feedback_id:'/finance/income',
  participant_id:'/pm/participants',session_metric_id:'/pm/live-intervals',
  room_id:'/pm/rooms',replacement_room_id:'/pm/rooms',
  employee_id:'/hr/employees',parent_id:'/hr/departments',department_id:'/hr/departments',position_id:'/hr/positions',client_id:'/pm/clients',
  room_ids:'/pm/rooms',project_id:'/pm/projects',leader_id:'/hr/employees',host_ids:'/hr/employees',host_id:'/hr/employees',applicant_id:'/hr/employees',
  second_host_id:'/hr/employees',control_id:'/hr/employees',
  project_room_id:'/pm/project-rooms',receipt_id:'/finance/receipts',
}
export const healthColors: Record<string,string> = { GREEN:'绿灯 · 正常', YELLOW:'黄灯 · 数据异常', RED:'红灯 · 严重异常或亏损' }
const monthlyRate = new Intl.NumberFormat('zh-CN', { style:'percent', minimumFractionDigits:2, maximumFractionDigits:2 })
const decimalMeasures = new Set([
  'target_settlement','planned_settlement','actual_settlement','recognized_income','base_service_fee',
  'month_income','month_invoiced','month_cash','month_applied','received_unbilled','sales_expense',
  'month_reimbursement_total','month_budget','used_budget','category_total','employee_month_gross','employee_month_net',
  'required_units','credited_units','rest_units','live_hours','sample_spend','expected',
  'commission_rate','performance_share','host_share_percent','second_host_share_percent','labor_percent',
])
export function display(key: string, value: unknown) {
  // 月结结果与详情展示中文业务口径，保留后端版本标识用于原单回查。
  if (key === 'result_basis_code' && typeof value === 'string') return ({ESTIMATE:'暂估',CONFIRMED:'确认来源',INCOMPLETE:'待补全'} as Record<string,string>)[value] ?? value
  if (key === 'income_basis_code' && typeof value === 'string') return ({ESTIMATED:'预估收入',RECOGNIZED:'确认收入',UNRESOLVED:'待核实'} as Record<string,string>)[value] ?? value
  if (key === 'implied_refund_rate') {
    if (value === '***') return value
    // 传输使用八位小数比例，显示时移为百分数，零退款与缺少依据分别展示。
    return typeof value === 'string' && /^(?:0(?:\.\d{1,8})?|1(?:\.0{1,8})?)$/.test(value)
      ? monthlyRate.format(Number(value)) : '不可计算'
  }
  if (key==='role_code' && typeof value==='string') return memberRoleNames[value] ?? value
  if (key==='health_code' && value===null) return '尚未标记'
  if ((key==='health_code' || key==='proposed_health_code') && typeof value==='string' && healthColors[value]) return healthColors[value]
  if (value === null || value === undefined || value === '') return '—'
  // 保留授权服务给出的脱敏标记，按字段口径区分时刻和月首日期。
  if (value === '***') return value
  if (key === 'is_effective' && typeof value === 'boolean') return value ? '已采用' : '未采用'
  if (key.endsWith('_at')) return formatDateTime(value)
  if (key.endsWith('_month') && typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value)) return value.slice(0, 7)
  if ((key === 'requires_source_review' || key === 'needs_review') && typeof value === 'boolean') return value ? '待复核' : '有效'
  if (typeof value === 'boolean') return value ? '有效' : '停用'
  if (/(?:^|_)(?:amount|balance|gmv|gsv|roi|ad_spend|cost)$/.test(key) || decimalMeasures.has(key)) return formatDecimal(value)
  if (['status_code','kind','from_state','to_state'].includes(key)) {
    const names: Record<string,string> = { DRAFT:'草稿',PUBLISHED:'已发布',CONFIRMED:'已确认',SUPERSEDED:'已有后续版本',INCOMPLETE:'待补齐',VOID:'已作废',ONGOING:'进行中',ENDED:'已结束',ALLOCATE:'核销',REVERSE:'冲回' }
    const states:Record<string,string>={ACTIVE:'启用',INACTIVE:'停用',DEPARTMENT:'待部门经理审批',LEADER:'待分管领导审批',FINANCE:'待财务审批',
      GENERAL:'待总经理审批',RETURNED:'已退回',APPROVED:'审批通过',DISCARDED:'已删除',CANCELLED:'已取消',PENDING:'待审批',REJECTED:'已驳回'}
    return names[String(value)] ?? states[String(value)] ?? String(value)
  }
  return options[key]?.[String(value)] ?? String(value)
}
export const lineFields = ['project_id','category_code','subcategory_code','description','amount','invoice_count','month_reimbursement_total','month_budget','used_budget','remark']
export const commandNames: Record<string,string> = { confirm:'确认', allocate:'核销', reverse:'冲回' }
export const commandFields: Record<string,string[]> = { confirm:[],allocate:['receipt_id','effective_on','amount'], reverse:['allocation_id','refund_id','effective_on','amount'] }


